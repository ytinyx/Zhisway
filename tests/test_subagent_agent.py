import asyncio
import json

from test_subagent_runner import Scripted

from zhisway.agent import Agent
from zhisway.agent.runtime import SessionRuntime
from zhisway.compact.state import SessionContext
from zhisway.conversation import Conversation
from zhisway.llm import StreamEvent, ToolCall
from zhisway.subagent.catalog import Catalog
from zhisway.tool import new_default_registry


def test_esc_handoff_keeps_child_running_and_pairs_receipts(tmp_path):
    from zhisway.tool.agent_tool import register_subagent_tools

    async def scenario():
        ready, release = asyncio.Event(), asyncio.Event()
        registry = new_default_registry(tmp_path)
        register_subagent_tools(registry)
        runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
        conversation = Conversation()
        responses = [
            ToolCall(
                "parent-call",
                "agent",
                '{"description":"check","prompt":"work","subagent_type":"explore"}',
            ),
            ToolCall("skipped", "write_file", '{"path":"no.txt","content":"bad"}'),
        ]

        class Provider(Scripted):
            async def stream(self, request):
                self.requests.append(request)
                request.mark_dispatched()
                if request.purpose == "subagent":
                    ready.set()
                    await release.wait()
                    yield StreamEvent(text="finished", done=True, finish_reason="stop")
                else:
                    yield StreamEvent(
                        done=True, finish_reason="tool_calls", tool_calls=responses
                    )

        provider = Provider()
        catalog = Catalog.load(tmp_path, home=tmp_path / "home")
        agent = Agent(provider, registry, runtime=runtime, catalog=catalog)
        terminal = None
        async for event in agent.run(conversation, "parent"):
            if event.foreground_task is not None:
                await asyncio.wait_for(ready.wait(), 3)
                assert runtime.tasks.move(event.foreground_task, "moved_to_background")
            if event.done:
                terminal = event
        assert terminal.outcome == "handed_off"
        (task,) = runtime.tasks.list()
        assert task.status == "running"
        parent, skipped = conversation.messages()[-1].tool_results
        assert parent.tool_call_id == "parent-call"
        assert json.loads(parent.content)["task_id"] == task.id
        assert skipped.tool_call_id == "skipped" and skipped.is_error
        assert not (tmp_path / "no.txt").exists()
        assert len(provider.requests) == 2
        release.set()
        await runtime.tasks.wait(task)
        assert task.result == "finished"
        assert runtime.tasks.notices.select(8192)[0].key == (task.id, 1)
        await runtime.tasks.close()

    asyncio.run(scenario())


def test_background_notification_consumes_at_adapter_boundary(tmp_path):
    from zhisway.tool.agent_tool import register_subagent_tools

    async def scenario():
        registry = new_default_registry(tmp_path)
        register_subagent_tools(registry)
        runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
        conversation = Conversation()
        runtime.tasks.notices.add("done", 1, "completed", "task-body-from-child")
        cancel = asyncio.Event()
        queued = []

        class Provider(Scripted):
            async def stream(self, request):
                queued.append(request)
                if len(queued) == 1:
                    cancel.set()
                    await asyncio.Event().wait()
                request.mark_dispatched()
                yield StreamEvent(text="read", done=True, finish_reason="stop")

        agent = Agent(
            Provider(),
            registry,
            runtime=runtime,
            catalog=Catalog.load(tmp_path, home=tmp_path / "home"),
        )
        async for _ in agent.run(conversation, "first", cancel=cancel):
            pass
        assert runtime.tasks.notices.select(8192)
        async for _ in agent.run(conversation, "second"):
            pass
        assert len(queued) == 2
        assert "task-body-from-child" in queued[1].reminder
        assert not runtime.tasks.notices.select(8192)
        assert "task-body-from-child" not in str(conversation.messages())
        await runtime.tasks.close()

    asyncio.run(scenario())
