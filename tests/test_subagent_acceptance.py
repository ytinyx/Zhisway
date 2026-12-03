import asyncio
import json

import pytest
from test_agent import (
    _anthropic_provider,
    _anthropic_stream,
    _openai_provider,
    _openai_stream,
)
from test_subagent_runner import Scripted

from zhisway.agent import Agent
from zhisway.agent.runtime import SessionRuntime
from zhisway.compact.state import SessionContext
from zhisway.conversation import Conversation
from zhisway.llm import StreamEvent, ToolCall
from zhisway.subagent.catalog import Catalog
from zhisway.tool import new_default_registry
from zhisway.tool.agent_tool import register_subagent_tools


def bundled(root, provider, *, background=True):
    registry = new_default_registry(root)
    register_subagent_tools(registry)
    runtime = SessionRuntime(SessionContext.create(root), 128_000)
    runtime.tasks.enabled = background
    catalog = Catalog.load(root, home=root / "home")
    agent = Agent(provider, registry, runtime=runtime, catalog=catalog)
    return runtime, agent


def response(*calls):
    return StreamEvent(done=True, finish_reason="tool_calls", tool_calls=list(calls))


def delegated(call_id, **values):
    return ToolCall(
        call_id,
        "agent",
        json.dumps({"prompt": "finite job", "description": "work"} | values),
    )


def final(text="done"):
    return StreamEvent(text=text, done=True, finish_reason="stop")


async def run(agent, question="synthetic"):
    conversation = Conversation()
    events = [event async for event in agent.run(conversation, question)]
    return conversation, events


def test_definition_unknown_role_and_disabled_background(tmp_path):
    provider = Scripted(
        response(
            delegated("bad", subagent_type="missing"),
            delegated("fork"),
            delegated("ok", subagent_type="Explore", run_in_background=True),
        ),
        final("child-result"),
        final("parent-result"),
    )
    runtime, agent = bundled(tmp_path, provider, background=False)
    conversation, events = asyncio.run(run(agent))
    assert events[-1].outcome == "success"
    child = provider.requests[1]
    assert child.purpose == "subagent"
    assert child.messages[0].content == "finite job"
    assert "子 Agent 角色指令" in child.system.environment
    assert "explore" in provider.requests[0].system.environment
    assert {tool.name for tool in child.tools} <= {"glob", "grep", "read_file"}
    results = conversation.messages()[-2].tool_results
    assert [result.tool_call_id for result in results] == ["bad", "fork", "ok"]
    assert json.loads(results[0].content)["error"] == "unknown_subagent_type"
    assert results[1].is_error and "无法 Fork" in results[1].content
    assert not results[2].is_error and results[2].content == "child-result"
    assert not runtime.tasks.list()


def test_fork_backpressure_and_faked_delegate_is_blocked(tmp_path):
    forged = delegated("forged", subagent_type="explore")
    seen = []

    class Provider(Scripted):
        async def stream(self, request):
            request.mark_dispatched()
            self.requests.append(request)
            if request.purpose == "chat":
                if request.messages[-1].tool_results:
                    seen.extend(request.messages[-1].tool_results)
                    yield final()
                else:
                    yield response(delegated("fork"))
            elif not request.messages[-1].tool_results:
                assert "agent" in {tool.name for tool in request.tools}
                yield response(forged)
            else:
                assert "agent" not in {tool.name for tool in request.tools}
                seen.extend(request.messages[-1].tool_results)
                yield final("child-only")

    async def check():
        provider = Provider()
        runtime, agent = bundled(tmp_path, provider)
        _, events = await run(agent)
        assert events[-1].outcome == "success"
        (task,) = runtime.tasks.list()
        await runtime.tasks.wait(task)
        assert task.result == "child-only"
        rejected = next(result for result in seen if result.tool_call_id == "forged")
        assert rejected.is_error and "不能再委派" in rejected.content
        launched = next(result for result in seen if result.tool_call_id == "fork")
        assert json.loads(launched.content)["task_id"] == task.id
        await runtime.tasks.close()

    asyncio.run(check())


def test_timeout_and_followup_keep_same_handle_and_history(tmp_path, monkeypatch):
    from zhisway.subagent import dispatch

    monkeypatch.setattr(dispatch, "AUTO_BACKGROUND_SECONDS", 0.03)
    release = asyncio.Event()

    class Provider(Scripted):
        async def stream(self, request):
            self.requests.append(request)
            request.mark_dispatched()
            incoming = request.messages[-1]
            if request.purpose == "subagent":
                if incoming.content == "finite job":
                    await release.wait()
                    yield final("prior-child-result")
                else:
                    assert any(
                        message.content == "prior-child-result"
                        for message in request.messages
                    )
                    yield final("continued-child-result")
            elif incoming.tool_results:
                yield final()
            elif incoming.content == "first":
                yield response(delegated("one", subagent_type="explore", name="worker"))
            else:
                yield response(
                    ToolCall("list", "task_list", "{}"),
                    ToolCall(
                        "send", "send_message", '{"name":"worker","message":"next"}'
                    ),
                )

    async def check():
        provider = Provider()
        runtime, agent = bundled(tmp_path, provider)
        first, _ = await run(agent, "first")
        (task,) = runtime.tasks.list()
        assert task.status == "running"
        receipt = json.loads(first.messages()[-2].tool_results[0].content)
        assert receipt == {"task_id": task.id, "status": "timed_out_to_background"}
        release.set()
        await runtime.tasks.wait(task)
        second, _ = await run(agent, "second")
        await runtime.tasks.wait(task)
        assert task.round == 2 and task.result == "continued-child-result"
        listed, resumed = second.messages()[-2].tool_results
        assert json.loads(listed.content)[0]["id"] == task.id
        assert json.loads(resumed.content)["task_id"] == task.id
        assert sum(req.purpose == "subagent" for req in provider.requests) == 2
        await runtime.tasks.close()

    asyncio.run(check())


@pytest.mark.parametrize("protocol", ["anthropic", "openai"])
def test_adapter_records_notice_and_tool_receipt_once(tmp_path, monkeypatch, protocol):
    bodies = []
    args = '{"prompt":"limited task","description":"check","subagent_type":"explore"}'
    if protocol == "openai":
        provider = _openai_provider(
            monkeypatch,
            [
                _openai_stream(
                    pieces=[(0, "paired", "agent", args)], reason="tool_calls"
                ),
                _openai_stream(text="child"),
                _openai_stream(text="main"),
            ],
            bodies,
        )
    else:
        provider = _anthropic_provider(
            monkeypatch,
            [
                _anthropic_stream(
                    tools=[("paired", "agent", (args,))], reason="tool_use"
                ),
                _anthropic_stream("child"),
                _anthropic_stream("main"),
            ],
            bodies,
        )

    async def check():
        runtime, agent = bundled(tmp_path, provider)
        runtime.tasks.notices.add("one", 1, "completed", "extra </task-notification>")
        try:
            _, events = await run(agent)
            assert events[-1].outcome == "success"
            encoded = [json.dumps(item, ensure_ascii=False) for item in bodies]
            assert encoded[0].count("</task-notification>") == 1
            assert all("task-notification" not in data for data in encoded[1:])
            assert "paired" in encoded[2] and "child" in encoded[2]
            assert not runtime.tasks.notices.select(4096)
        finally:
            await provider.aclose()
            await runtime.tasks.close()

    asyncio.run(check())
