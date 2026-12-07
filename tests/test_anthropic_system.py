import asyncio
import json

import pytest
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
from zhisway.prompt.environment import Environment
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
        assert all(item.usage.cache_read_reported for item in events if item.usage)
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


@pytest.mark.parametrize(
    ("factory", "reply", "reported"),
    [
        (_openai_provider, _openai_stream(text="青禾"), False),
        (_anthropic_provider, _anthropic_stream("青禾"), False),
        (
            _openai_provider,
            _openai_stream(text="青禾").replace(
                b'"total_tokens": 17',
                b'"total_tokens": 17, "prompt_cache_hit_tokens": 0, '
                b'"prompt_tokens_details": {"cached_tokens": 5}',
            ),
            True,
        ),
        (
            _anthropic_provider,
            _anthropic_stream("青禾").replace(
                b'"input_tokens": 12, "output_tokens": 0',
                b'"input_tokens": 12, "output_tokens": 0, "cache_read_input_tokens": 0',
            ),
            True,
        ),
    ],
)
def test_providers_distinguish_unreported_cache_from_zero(
    monkeypatch, factory, reply, reported
):
    provider = factory(monkeypatch, [reply], [])

    async def check():
        try:
            return [
                event.usage async for event in provider.stream(Request()) if event.usage
            ]
        finally:
            await provider.aclose()

    (usage,) = asyncio.run(check())
    assert usage.cache_read == 0
    assert usage.cache_read_reported is reported


@pytest.mark.parametrize("protocol", ["anthropic", "openai"])
def test_changed_environment_preserves_the_stable_wire_prefix(
    tmp_path, monkeypatch, protocol
):
    bodies = []
    if protocol == "anthropic":
        reply = _anthropic_stream("收到")
        provider = _anthropic_provider(monkeypatch, [reply, reply], bodies)
    else:
        reply = _openai_stream(text="收到")
        provider = _openai_provider(monkeypatch, [reply, reply], bodies)

    snapshots = iter((("before", "0 个改动"), ("after", "1 个改动")))

    def changing_environment(version, model):
        directory, git_status = next(snapshots)
        return Environment(
            str(tmp_path / directory), "win32", "2026-11-29", git_status, version, model
        )

    monkeypatch.setattr("zhisway.agent.agent.gather_environment", changing_environment)
    conv = Conversation()

    async def run():
        agent = Agent(provider, new_default_registry(tmp_path))
        try:
            for question in ("先规划", "接着规划"):
                events = [event async for event in agent.run(conv, question, Mode.PLAN)]
                assert events[-1].done
        finally:
            await provider.aclose()

    asyncio.run(run())
    first, second = bodies
    assert len(first["tools"]) == 3
    assert json.dumps(first["tools"]) == json.dumps(second["tools"])
    if protocol == "anthropic":
        fixed_before, env_before = first["system"]
        fixed_after, env_after = second["system"]
        assert json.dumps(fixed_before) == json.dumps(fixed_after)
        assert fixed_before["cache_control"] == {"type": "ephemeral"}
        assert "cache_control" not in env_before and "cache_control" not in env_after
        before, after = env_before["text"], env_after["text"]
        assert second["messages"][-1]["role"] == "user"
        reminder = second["messages"][-1]["content"][-1]["text"]
    else:
        for body in bodies:
            assert [msg["role"] for msg in body["messages"]].count("system") == 1
        fixed_before, sep_before, before = first["messages"][0]["content"].partition(
            "\n\n环境信息\n"
        )
        fixed_after, sep_after, after = second["messages"][0]["content"].partition(
            "\n\n环境信息\n"
        )
        assert sep_before and sep_after
        assert fixed_before.encode() == fixed_after.encode()
        assert second["messages"][-1]["role"] == "user"
        reminder = second["messages"][-1]["content"]
    assert str(tmp_path / "before") in before and "0 个改动" in before
    assert str(tmp_path / "after") in after and "1 个改动" in after
    assert reminder.startswith("<system-reminder>\n") and "/do" in reminder
    assert "<system-reminder>" not in repr(conv.messages())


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
