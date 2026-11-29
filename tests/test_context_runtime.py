import asyncio
import json

import httpx2 as httpx
import pytest
from test_agent import _anthropic_stream, _openai_stream, _run_agent, _ScriptProvider

from zhisway.agent import Agent
from zhisway.agent.runtime import SessionRuntime
from zhisway.compact.compact import TriggerKind
from zhisway.compact.state import SessionContext
from zhisway.config import ProviderConfig
from zhisway.conversation import Conversation
from zhisway.llm import PromptTooLongError, StreamEvent, ToolCall, Usage, new_provider
from zhisway.permission.engine import new_engine
from zhisway.tool import new_default_registry

_SUMMARY = "<analysis>discard</analysis><summary>此前用代号青禾沟通。继续回答最新问题。</summary>"


def test_history_replacement_copies_input_and_output():
    convo = Conversation()
    convo.add_user("青禾")
    items = convo.messages()
    convo.replace_messages(items)
    items[0].content = "本地改动"
    exposed = convo.messages()
    exposed[0].content = "读端改动"
    assert convo.messages()[0].content == "青禾"


def test_agent_spill_can_be_read_back_with_full_text(tmp_path):
    (tmp_path / "note.txt").write_bytes(
        ("START\r\n" + "青禾" * 14_000 + "\nEND").encode("utf-8")
    )
    runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
    readback = (
        (runtime.session.spill_dir / "read_original").relative_to(tmp_path).as_posix()
    )

    class Provider:
        name = "Fixture"
        model = "mock"

        def __init__(self):
            self.requests = []

        async def stream(self, request):
            self.requests.append(request)
            index = len(self.requests)
            if index in (1, 2):
                path = "note.txt" if index == 1 else readback
                call_id = "read_original" if index == 1 else "read_spill"
                yield StreamEvent(
                    done=True,
                    tool_calls=[
                        ToolCall(call_id, "read_file", json.dumps({"path": path}))
                    ],
                    finish_reason="tool_calls",
                )
            else:
                yield StreamEvent(text="找到了结尾 END")
                yield StreamEvent(usage=Usage(3000, 9))
                yield StreamEvent(done=True)

    provider = Provider()
    engine = new_engine(tmp_path, user_home=tmp_path / "home")
    agent = Agent(
        provider,
        new_default_registry(tmp_path),
        runtime=runtime,
        permission_engine=engine,
    )
    convo = Conversation()
    assert asyncio.run(_run_agent(agent, convo, "读青禾"))[-1].done
    assert len(provider.requests) == 3
    preview = provider.requests[1].messages[-1].tool_results[0].content
    assert "原文保存到" in preview and "\\tool-results\\" not in preview
    restored = provider.requests[2].messages[-1].tool_results[0].content
    assert restored.endswith("END") and "青禾" * 14_000 in restored
    assert [path.name for path in runtime.session.spill_dir.iterdir()] == [
        "read_original"
    ]
    files = runtime.recovery.snapshot()
    assert len(files) == 1 and files[0].path == "note.txt"
    assert files[0].content.startswith("START\r\n青禾")
    assert runtime.anchor == 3009 and runtime.anchor_len == len(convo.messages())


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
@pytest.mark.parametrize("fail_again", [False, True])
def test_agent_emergency_retries_the_same_question_through_both_sdks(
    tmp_path, monkeypatch, protocol, fail_again
):
    from anthropic import AsyncAnthropic
    from openai import AsyncOpenAI

    from zhisway.llm import anthropic_provider, openai_provider

    requests = []

    def reply(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1 or (len(requests) == 3 and fail_again):
            return httpx.Response(
                400, json={"error": {"message": "Prompt is too long"}}
            )
        text = _SUMMARY if len(requests) == 2 else "记住了青禾"
        stream = (
            _openai_stream(text=text)
            if protocol == "openai"
            else _anthropic_stream(text)
        )
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=stream
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    if protocol == "openai":
        monkeypatch.setattr(
            openai_provider,
            "AsyncOpenAI",
            lambda **opts: AsyncOpenAI(http_client=client, **opts),
        )
    else:
        monkeypatch.setattr(
            anthropic_provider,
            "AsyncAnthropic",
            lambda **opts: AsyncAnthropic(http_client=client, **opts),
        )

    async def check():
        provider = new_provider(
            ProviderConfig("Fixture", protocol, "placeholder", "mock")
        )
        runtime = SessionRuntime(SessionContext.create(tmp_path), 100_000)
        convo = Conversation()
        for index in range(8):
            convo.add_user(f"旧任务 {index} " + "x" * 6000)
            convo.add_assistant("旧过程 " + "x" * 3000)
        before = convo.messages()
        runtime.anchor = 7000
        runtime.anchor_len = len(before)
        try:
            agent = Agent(provider, new_default_registry(tmp_path), runtime=runtime)
            events = await _run_agent(agent, convo, "记得刚才的青禾吗")
        finally:
            await provider.aclose()
        if fail_again:
            assert isinstance(events[-1].err, PromptTooLongError)
            assert convo.messages() == before
            assert (runtime.anchor, runtime.anchor_len) == (7000, len(before))
        else:
            assert events[-1].done
            assert convo.messages()[-1].content == "记住了青禾"
        assert [e.compact.trigger for e in events if e.compact is not None] == [
            TriggerKind.EMERGENCY,
            TriggerKind.EMERGENCY,
        ]

    asyncio.run(check())
    assert len(requests) == 3
    assert "tools" not in requests[1]
    assert requests[0]["tools"] == requests[-1]["tools"]
    assert "记得刚才的青禾吗" in str(requests[-1]["messages"])
    assert "旧任务 0" not in str(requests[-1]["messages"])
    assert "discard" not in str(requests[-1]["messages"])


def test_manual_success_already_has_committed_history(tmp_path):
    from zhisway.permission import Mode

    async def check():
        cancel = asyncio.Event()
        convo = Conversation()
        convo.add_user("青禾")
        convo.add_assistant("收到")
        provider = _ScriptProvider([StreamEvent(text=_SUMMARY), StreamEvent(done=True)])
        runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
        agent = Agent(provider, new_default_registry(tmp_path), runtime=runtime)
        async for event in agent.run_force_compact(convo, Mode.DEFAULT, cancel):
            assert not event.error
            if event.after_tokens is not None:
                assert convo.messages()[0].content.startswith("## 历史会话摘要")
                cancel.set()

    asyncio.run(check())


def test_provider_cannot_reuse_a_spilled_response_id(tmp_path):
    (tmp_path / "first.txt").write_text("A" * 60_000, encoding="utf-8")
    (tmp_path / "second.txt").write_text("B" * 60_000, encoding="utf-8")
    runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
    provider = _ScriptProvider(
        *[
            [
                StreamEvent(
                    done=True,
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall("repeated", "read_file", json.dumps({"path": path}))
                    ],
                )
            ]
            for path in ("first.txt", "second.txt")
        ],
        [StreamEvent(text="完成"), StreamEvent(done=True)],
    )
    agent = Agent(provider, new_default_registry(tmp_path), runtime=runtime)
    result = asyncio.run(_run_agent(agent, Conversation(), "读取两个测试文本"))
    assert result[-1].err.kind == "protocol"
    assert len(provider.requests) == 2
    assert (
        (runtime.session.spill_dir / "repeated")
        .read_text(encoding="utf-8")
        .endswith("A" * 20)
    )
    assert [item.path for item in runtime.recovery.snapshot()] == ["first.txt"]
