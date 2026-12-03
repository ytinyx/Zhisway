import asyncio

import pytest
from test_commands_tui import displayed, make_app
from test_skills_catalog import put

from zhisway.compact.summary_prompt import SUMMARY_BRIDGE_TEXT, SummaryMessage
from zhisway.config import ProviderConfig
from zhisway.llm import Message, ProviderError, StreamEvent, ToolCall, Usage
from zhisway.permission import Mode, Outcome
from zhisway.permission.engine import new_engine
from zhisway.session import load_session
from zhisway.skills import SkillError
from zhisway.skills.service import SkillService
from zhisway.skills.summary import history_text, summary_request
from zhisway.tool import new_default_registry
from zhisway.tui.stream import _agent


def test_history_is_text_only_and_recent_excludes_compaction():
    history = [
        SummaryMessage(
            "user", "OLD SUMMARY\nPRIVATE-ATTACHMENT", has_bridge=True, summary_end=11
        ),
        Message("assistant", SUMMARY_BRIDGE_TEXT),
        *[Message("user", f"turn-{n}") for n in range(7)],
        Message(
            "assistant",
            "unpaired bot reveal",
            tool_calls=[ToolCall("id", "bash", "{}")],
        ),
        Message("tool", "DO-NOT-SEND"),
    ]
    assert [item.content for item in history_text(history, "recent")] == [
        f"turn-{n}" for n in range(2, 7)
    ]
    assert [item.content for item in history_text(history, "full")][:2] == [
        "OLD SUMMARY",
        "turn-0",
    ]
    assert not history_text(history, "none")
    with pytest.raises(SkillError, match="预算"):
        summary_request(history[:3], 20_000)


@pytest.mark.parametrize("source", ["command", "model"])
@pytest.mark.parametrize("background", ["none", "recent", "full"])
def test_fork_routes_background_and_result(tmp_path, monkeypatch, source, background):
    put(
        tmp_path,
        "inspect",
        "inspect",
        f"mode: fork\nfork_context: {background}\n",
        "FORK-DIRECTIVE $ARGUMENTS",
    )
    registry = new_default_registry(tmp_path)
    app, provider, session = make_app(
        tmp_path,
        monkeypatch,
        registry=registry,
        skills=SkillService(tmp_path, registry),
    )

    async def scripted(request):
        provider.requests.append(request)
        if request.purpose == "skill_summary":
            assert "early-marker" in request.messages[0].content
            assert "current-request" not in request.messages[0].content
            assert request.max_output_tokens and not request.tools
            yield StreamEvent(
                text="<summary>early-marker summarized</summary>",
                done=True,
                finish_reason="stop",
                usage=Usage(25, 6),
            )
        elif request.purpose == "skill_fork":
            messages = [item.content for item in request.messages]
            assert messages[-1] == "FORK-DIRECTIVE current-request"
            if background == "none":
                assert len(messages) == 1
            elif background == "recent":
                assert messages[:-1] == [f"step-{n}" for n in range(2, 7)]
            else:
                assert len(messages) == 2 and "early-marker summarized" in messages[0]
            yield StreamEvent(
                text="isolated-finish",
                done=True,
                finish_reason="stop",
                usage=Usage(52, 11),
            )
        elif not request.messages[-1].tool_results:
            yield StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[ToolCall("fork-call", "load_skill", '{"name":"inspect"}')],
            )
        else:
            [receipt] = request.messages[-1].tool_results
            assert (
                receipt.tool_call_id == "fork-call"
                and receipt.content == "isolated-finish"
            )
            yield StreamEvent(
                text="main-finish",
                done=True,
                finish_reason="stop",
                usage=Usage(101, 14),
            )

    monkeypatch.setattr(provider, "stream", scripted)

    async def check():
        async with app.run_test(size=(88, 26)):
            app.conv.add_user("early-marker")
            for n in range(7):
                app.conv.add_assistant(f"step-{n}")
            await app.submit(
                "/inspect current-request" if source == "command" else "current-request"
            )
            assert app._stream_task is not None
            await asyncio.wait_for(app._stream_task, 4)
            purposes = [request.purpose for request in provider.requests]
            middle = (["skill_summary"] if background == "full" else []) + [
                "skill_fork"
            ]
            assert purposes == (
                middle if source == "command" else ["chat", *middle, "chat"]
            )
            assert app._usage.output_tokens == 11 + (
                6 if background == "full" else 0
            ) + (14 if source == "model" else 0)
            assert app._runtime.anchor == (115 if source == "model" else 0)
        if source == "command":
            loaded = load_session(session)
            assert loaded.title
            assert [item.content for item in loaded.messages] == [
                "/inspect current-request",
                "isolated-finish",
            ]
        assert [
            path
            for path in session.session_dir.parent.iterdir()
            if not path.name.startswith(".")
        ] == [session.session_dir]
        assert not list(session.session_dir.glob(".fork-*"))

    asyncio.run(check())


def test_cross_endpoint_decline_sends_no_requests(tmp_path, monkeypatch):
    put(
        tmp_path, "inspect", "inspect", "mode: fork\nmodel: other\nfork_context: full\n"
    )
    registry = new_default_registry(tmp_path)
    service = SkillService(tmp_path, registry)
    app, provider, _ = make_app(
        tmp_path, monkeypatch, registry=registry, skills=service
    )

    async def check():
        async with app.run_test():
            app.providers.append(
                ProviderConfig(
                    "other",
                    "openai",
                    "placeholder",
                    "alternate",
                    "https://example.test/v1",
                )
            )
            events = []
            async for event in _agent(app).run(
                app.conv, "/inspect", skill=service.skill("inspect"), origin="command"
            ):
                events.append(event)
                if event.approval:
                    assert "example.test" in event.approval.details
                    assert not event.approval.allow_forever
                    event.approval.respond.set_result(Outcome.DENY_ONCE)
            assert not provider.requests
            assert "拒绝" in events[-1].notice

    asyncio.run(check())


@pytest.mark.parametrize("cancelled", [False, True])
def test_summary_failure_always_stops_before_child(tmp_path, monkeypatch, cancelled):
    put(tmp_path, "inspect", "inspect", "mode: fork\nfork_context: full\n")
    registry = new_default_registry(tmp_path)
    service = SkillService(tmp_path, registry)
    app, provider, _ = make_app(
        tmp_path, monkeypatch, registry=registry, skills=service
    )
    cancel = asyncio.Event()

    async def scripted(request):
        provider.requests.append(request)
        if cancelled:
            cancel.set()
        yield StreamEvent(err=ProviderError("request"))

    monkeypatch.setattr(provider, "stream", scripted)

    async def check():
        async with app.run_test():
            events = [
                event
                async for event in _agent(app).run(
                    app.conv,
                    "/inspect",
                    cancel=cancel,
                    skill=service.skill("inspect"),
                )
            ]
            assert [request.purpose for request in provider.requests] == [
                "skill_summary"
            ]
            assert ("取消" if cancelled else "摘要") in events[-1].notice

    asyncio.run(check())


def test_fork_file_write_uses_the_parent_rewind_checkpoint(tmp_path, monkeypatch):
    put(tmp_path, "inspect", "inspect", "mode: fork\nallowed_tools: [write_file]\n")
    registry = new_default_registry(tmp_path)
    service = SkillService(tmp_path, registry)
    app, provider, session = make_app(
        tmp_path,
        monkeypatch,
        registry=registry,
        skills=service,
        permission_engine=new_engine(tmp_path),
    )

    async def scripted(request):
        provider.requests.append(request)
        if len(provider.requests) == 1:
            yield StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCall(
                        "fork-write",
                        "write_file",
                        '{"path":"child.txt","content":"child"}',
                    )
                ],
            )
        else:
            assert not request.messages[-1].tool_results[0].is_error
            yield StreamEvent(text="fork saved", done=True, finish_reason="stop")

    monkeypatch.setattr(provider, "stream", scripted)

    async def check():
        async with app.run_test(size=(90, 30)) as pilot:
            approvals = []
            async for event in _agent(app).run(
                app.conv,
                "/inspect",
                Mode.DEFAULT,
                skill=service.skill("inspect"),
                origin="command",
            ):
                if event.approval:
                    approvals.append(event.approval.name)
                    event.approval.respond.set_result(Outcome.ALLOW_ONCE)
            assert approvals == ["write_file"]
            path = tmp_path / "child.txt"
            assert path.read_text() == "child"
            [checkpoint] = load_session(session).checkpoints
            await app.submit(f"/rewind {checkpoint.identifier} both")
            await pilot.pause()
            await pilot.click("#confirm-apply")
            for _ in range(20):
                if "已回退" in displayed(app):
                    break
                await pilot.pause(0.05)
            assert not path.exists() and not app.conv.messages()

    asyncio.run(check())


@pytest.mark.parametrize(
    "text, reason, expected",
    [
        ("", "stop", "空结果"),
        ("partial", "length", "截断"),
    ],
)
def test_incomplete_fork_is_not_a_success(
    tmp_path, monkeypatch, text, reason, expected
):
    put(tmp_path, "inspect", "inspect", "mode: fork\n")
    registry = new_default_registry(tmp_path)
    service = SkillService(tmp_path, registry)
    app, provider, _ = make_app(
        tmp_path, monkeypatch, registry=registry, skills=service
    )

    async def scripted(request):
        yield StreamEvent(text=text, done=True, finish_reason=reason)

    monkeypatch.setattr(provider, "stream", scripted)

    async def check():
        async with app.run_test():
            await app.submit("/inspect")
            await asyncio.wait_for(app._stream_task, 3)
            assert expected in app.conv.messages()[-1].content
            assert expected in displayed(app)

    asyncio.run(check())


def test_inline_delegates_only_original_terminal_arguments(tmp_path, monkeypatch):
    put(tmp_path, "outer", "outer", body="OUTER-PRIVATE $ARGUMENTS")
    put(tmp_path, "inner", "inner", "mode: fork\n", "INNER $ARGUMENTS")
    registry = new_default_registry(tmp_path)
    app, provider, _ = make_app(
        tmp_path,
        monkeypatch,
        registry=registry,
        skills=SkillService(tmp_path, registry),
    )

    async def scripted(request):
        provider.requests.append(request)
        if len(provider.requests) == 1:
            yield StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[ToolCall("delegate", "load_skill", '{"name":"inner"}')],
            )
        else:
            yield StreamEvent(text="ok", done=True, finish_reason="stop")

    monkeypatch.setattr(provider, "stream", scripted)

    async def check():
        async with app.run_test():
            await app.submit("/outer exact-argument")
            await asyncio.wait_for(app._stream_task, 3)
            assert provider.requests[1].purpose == "skill_fork"
            assert provider.requests[1].messages[-1].content == "INNER exact-argument"

    asyncio.run(check())
