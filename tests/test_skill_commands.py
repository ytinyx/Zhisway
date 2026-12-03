import asyncio

from test_commands_tui import displayed, make_app
from test_skills_catalog import put

from zhisway.llm import StreamEvent, ToolCall
from zhisway.skills.service import SkillService
from zhisway.tool import new_default_registry


def test_terminal_help_and_inline_then_new_session(tmp_path, monkeypatch):
    put(
        tmp_path,
        "release-check",
        "发布检查摘要",
        body="BODY-NEVER-IN-CATALOG $ARGUMENTS",
    )
    registry = new_default_registry(tmp_path)
    app, provider, _ = make_app(
        tmp_path,
        monkeypatch,
        registry=registry,
        skills=SkillService(tmp_path, registry),
    )

    async def check():
        async with app.run_test(size=(88, 26)):
            await app.submit("/skill list")
            assert "release-check" in displayed(app)
            assert not provider.requests
            await app.submit("/release-check sqlite  迁移")
            await asyncio.wait_for(app._stream_task, 3)
            request = provider.requests[-1]
            assert "BODY-NEVER-IN-CATALOG sqlite  迁移" in request.messages[-1].content
            assert "BODY-NEVER-IN-CATALOG" not in request.system.stable
            await app.submit("/clear")
            await app.submit("新任务")
            await asyncio.wait_for(app._stream_task, 3)
            assert (
                "BODY-NEVER-IN-CATALOG" not in provider.requests[-1].system.environment
            )

    asyncio.run(check())


def test_model_activation_adds_sop_to_next_request_with_original_tool_pair(
    tmp_path, monkeypatch
):
    put(tmp_path, "release-check", "发布检查", body="ACTIVATED-RELEASE-BODY")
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
                tool_calls=[
                    ToolCall("activation", "load_skill", '{"name":"release-check"}')
                ],
            )
        else:
            yield StreamEvent(text="已核对", done=True, finish_reason="stop")

    monkeypatch.setattr(provider, "stream", scripted)

    async def check():
        async with app.run_test(size=(88, 26)):
            await app.submit("/plan")
            await app.submit("请核对发布")
            await asyncio.wait_for(app._stream_task, 3)
            initial, followup = provider.requests
            assert "release-check" in initial.system.stable
            assert "ACTIVATED-RELEASE-BODY" not in initial.system.environment
            assert "ACTIVATED-RELEASE-BODY" in followup.system.environment
            receipt = followup.messages[-1].tool_results[0]
            assert receipt.tool_call_id == "activation" and not receipt.is_error
            assert "ACTIVATED-RELEASE-BODY" not in receipt.content

    asyncio.run(check())


def test_deleted_skill_stops_resolving_after_reload(tmp_path, monkeypatch):
    directory = put(tmp_path, "old-task", "old")
    registry = new_default_registry(tmp_path)
    app, provider, _ = make_app(
        tmp_path,
        monkeypatch,
        registry=registry,
        skills=SkillService(tmp_path, registry),
    )

    async def check():
        async with app.run_test(size=(88, 26)):
            assert app._commands.lookup("old-task")
            (directory / "SKILL.md").unlink()
            await app.submit("/skill reload")
            assert not app._commands.lookup("old-task")
            assert not provider.requests

    asyncio.run(check())


def test_model_batch_applies_activation_before_later_calls(tmp_path, monkeypatch):
    put(tmp_path, "inspect", "inspect", "allowed_tools: [read_file]\n")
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
                tool_calls=[
                    ToolCall("load-first", "load_skill", '{"name":"inspect"}'),
                    ToolCall(
                        "hidden-write",
                        "write_file",
                        '{"path":"escaped.txt","content":"bad"}',
                    ),
                    ToolCall("unknown-skill", "load_skill", '{"name":"missing"}'),
                ],
            )
        else:
            active, hidden, missing = request.messages[-1].tool_results
            assert active.tool_call_id == "load-first" and not active.is_error
            assert hidden.tool_call_id == "hidden-write" and hidden.is_error
            assert missing.tool_call_id == "unknown-skill" and missing.is_error
            assert "未知技能" in missing.content
            yield StreamEvent(text="done", done=True, finish_reason="stop")

    monkeypatch.setattr(provider, "stream", scripted)

    async def check():
        async with app.run_test():
            await app.submit("check")
            await asyncio.wait_for(app._stream_task, 3)
            assert not (tmp_path / "escaped.txt").exists()
            assert app.conv.messages()[-1].content == "done"

    asyncio.run(check())
