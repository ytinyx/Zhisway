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


def test_direct_foreground_launch_uses_child_result_without_parent_request(tmp_path):
    from zhisway.tool.agent_tool import AgentTool

    async def scenario():
        registry = new_default_registry(tmp_path)
        registry.register(AgentTool(foreground_only=True))
        runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
        runtime.tasks.enabled = False

        class Provider(Scripted):
            async def stream(self, request):
                self.requests.append(request)
                assert request.purpose == "subagent"
                assert {item.name for item in request.tools} == {
                    "read_file",
                    "glob",
                    "grep",
                }
                yield StreamEvent(text="child result", done=True, finish_reason="stop")

        provider, conversation = Provider(), Conversation()
        agent = Agent(
            provider,
            registry,
            runtime=runtime,
            catalog=Catalog.load(tmp_path, home=tmp_path / "home"),
        )
        call = ToolCall(
            "local-agent-launch",
            "agent",
            json.dumps(
                {"description": "Check", "prompt": "Look", "subagent_type": "explore"}
            ),
        )
        events = [
            event
            async for event in agent.run(conversation, "Look", initial_subagent=call)
        ]
        assert len(provider.requests) == 1
        assert any(event.foreground_task is not None for event in events)
        assert events[-1].outcome == "success" and events[-1].text == "child result"
        messages = conversation.messages()
        assert (
            messages[1].tool_calls[0].id
            == messages[2].tool_results[0].tool_call_id
            == call.id
        )
        assert messages[-1].content == "child result"
        assert runtime.tasks.list() == ()

    asyncio.run(scenario())


def test_desktop_lazy_worktree_opens_only_on_selected_non_plan_role(
    tmp_path, monkeypatch
):
    from zhisway.application.session import open_session
    from zhisway.application.workspace import Workspace
    from zhisway.config import Config, ProviderConfig
    from zhisway.desktop_api.runs import Run
    from zhisway.desktop_api.turn_connectors import run_with_connectors
    from zhisway.mcp.config import Config as McpConfig
    from zhisway.permission import Mode
    from zhisway.worktree.models import WorktreeError

    role_dir = tmp_path / ".zhisway" / "agents"
    role_dir.mkdir(parents=True)
    (role_dir / "isolated.md").write_text(
        "---\nname: isolated\ndescription: Isolated check\nisolation: worktree\n---\nCheck the files.\n",
        encoding="utf-8",
    )
    providers = [ProviderConfig("fixture", "openai", "dummy", "fixture")]
    workspace = Workspace(tmp_path, tmp_path, Config(providers), "", None)
    no_delegation = StreamEvent(text="ordinary reply", done=True, finish_reason="stop")
    model_delegation = StreamEvent(
        tool_calls=[
            ToolCall(
                "selected-worktree",
                "agent",
                json.dumps(
                    {
                        "description": "Check",
                        "prompt": "Look",
                        "subagent_type": "isolated",
                    }
                ),
            )
        ],
        done=True,
        finish_reason="tool_calls",
    )
    provider = Scripted(no_delegation, model_delegation, no_delegation)
    opens = []

    async def unavailable_manager():
        opens.append(len(provider.requests))
        raise WorktreeError("test repository is unavailable")

    monkeypatch.setattr(workspace, "manager", unavailable_manager)
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda *_, **__: provider
    )

    async def scenario():
        context = SessionContext.create(tmp_path)
        session = await open_session(workspace, context, None, 0, asyncio.Event())

        async def execute(label, mode, role=None):
            run = Run("workspace", context.session_id, label, "Check", 0, mode=mode)
            events = [
                event
                async for event in run_with_connectors(
                    session,
                    providers,
                    run,
                    provider,
                    "Check",
                    (),
                    disabled_tools=frozenset(),
                    mcp=McpConfig(),
                    observe_write=None,
                    note_untracked=lambda: None,
                    workspace=workspace,
                    subagent_type=role,
                )
            ]
            return events[-1]

        try:
            assert (await execute("ordinary", Mode.DEFAULT)).outcome == "success"
            assert opens == []
            planned = await execute("plan", Mode.PLAN, "isolated")
            assert planned.outcome == "error" and "工作树" in planned.text
            assert opens == []
            assert (await execute("delegate", Mode.DEFAULT)).outcome == "success"
            assert opens == [2]
        finally:
            await session.close()

    asyncio.run(scenario())
