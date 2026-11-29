import asyncio

from test_agent import (
    _anthropic_provider,
    _anthropic_stream,
    _calls,
    _openai_provider,
    _openai_stream,
)

from zhisway.agent import Agent, Mode
from zhisway.conversation import Conversation
from zhisway.llm import (
    Message,
    Request,
    StreamEvent,
    System,
    ToolCall,
    ToolResult,
    Usage,
)
from zhisway.prompt.reminder import plan_reminder, system_reminder
from zhisway.tool import new_default_registry


def test_system_and_reminder_follow_both_wire_formats(tmp_path, monkeypatch):
    anthropic = _anthropic_stream("青禾").replace(
        b'"input_tokens": 12, "output_tokens": 0',
        b'"input_tokens": 12, "output_tokens": 0, "cache_creation_input_tokens": 7, "cache_read_input_tokens": 4',
    )
    openai = _openai_stream(text="青禾").replace(
        b'"total_tokens": 17',
        b'"total_tokens": 17, "prompt_tokens_details": {"cached_tokens": 4}',
    )
    reminder = system_reminder("继续计划")
    messages = [
        Message("user", "读青禾"),
        Message(
            "assistant",
            tool_calls=[ToolCall("read", "read_file", '{"path":"qinghe.txt"}')],
        ),
        Message("tool", tool_results=[ToolResult("read", "青禾")]),
    ]
    for factory, reply, expected in [
        (_anthropic_provider, anthropic, Usage(23, 5, cache_write=7, cache_read=4)),
        (_openai_provider, openai, Usage(12, 5, cache_read=4)),
    ]:
        bodies = []
        provider = factory(monkeypatch, [reply], bodies)
        request = Request(
            messages,
            new_default_registry(tmp_path).definitions(),
            System("固定段", "环境段"),
            reminder,
        )

        async def stream(active, active_request):
            try:
                return [event async for event in active.stream(active_request)]
            finally:
                await active.aclose()

        events = asyncio.run(stream(provider, request))
        assert [item.usage for item in events if item.usage] == [expected]
        body = bodies[0]
        if factory is _anthropic_provider:
            assert body["system"] == [
                {
                    "type": "text",
                    "text": "固定段",
                    "cache_control": {"type": "ephemeral"},
                },
                {"type": "text", "text": "环境段"},
            ]
            assert [item["type"] for item in body["messages"][-1]["content"]] == [
                "tool_result",
                "text",
            ]
            assert body["messages"][-1]["content"][-1]["text"] == reminder
        else:
            assert body["messages"][0]["content"] == "固定段\n\n环境段"
            assert body["messages"][-2]["tool_call_id"] == "read"
            assert body["messages"][-1] == {"role": "user", "content": reminder}
    assert reminder not in repr(messages)


def test_plan_reminder_interval_and_history_isolation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    requests = []

    class Provider:
        name = model = "stub"

        async def stream(self, req):
            requests.append(req)
            if len(requests) < 5:
                yield _calls(str(len(requests)), "read_file", {"path": "qinghe.txt"})
            else:
                yield StreamEvent(usage=Usage(6, 2, cache_read=3))
                yield StreamEvent(text="计划完成")
                yield StreamEvent(done=True)

    (tmp_path / "qinghe.txt").write_text("青禾", encoding="utf-8")
    conv = Conversation()

    async def run():
        agent = Agent(
            Provider(), new_default_registry(tmp_path), version="stable-version"
        )
        return [event async for event in agent.run(conv, "做计划", mode=Mode.PLAN)]

    events = asyncio.run(run())
    assert len(requests) == 5 and events[-1].done
    assert [request.reminder for request in requests] == [
        plan_reminder(i in (1, 5)) for i in range(1, 6)
    ]
    assert len({request.system.stable for request in requests}) == 1
    assert all("stable-version" in request.system.environment for request in requests)
    assert any(event.usage and event.usage.cache_read == 3 for event in events)
    assert "<system-reminder>" not in repr(conv.messages())
