import asyncio

from test_hook_config import put as put_hooks
from test_hook_tui import wait_idle
from test_subagent_catalog import put as put_role
from test_subagent_runner import Scripted

from zhisway.compact.state import SessionContext
from zhisway.config import ProviderConfig
from zhisway.hooks.engine import HookEngine
from zhisway.llm import StreamEvent, ToolCall
from zhisway.subagent.catalog import Catalog
from zhisway.tool import new_default_registry
from zhisway.tui import select
from zhisway.tui.app import ZhiswayApp


def make_app(tmp_path, monkeypatch, provider, hooks=None):
    monkeypatch.setattr(select, "new_provider", lambda *_args, **_kwargs: provider)
    return ZhiswayApp(
        [ProviderConfig("Fixture", "openai", "test-only", "fixture")],
        new_default_registry(tmp_path),
        session=SessionContext.create(tmp_path),
        hooks=hooks,
        catalog=Catalog.load(tmp_path, home=tmp_path / "home"),
    )


def test_tui_esc_moves_and_ctrl_c_cancels(tmp_path, monkeypatch):
    from zhisway.session.load import load_session

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        followup = asyncio.Event()

        class Provider(Scripted):
            async def stream(self, request):
                request.mark_dispatched()
                if request.purpose == "subagent":
                    entered.set()
                    await release.wait()
                    yield StreamEvent(
                        text="sub result", done=True, finish_reason="stop"
                    )
                elif request.messages[-1].content == "second":
                    followup.set()
                    await asyncio.Event().wait()
                else:
                    yield StreamEvent(
                        tool_calls=[
                            ToolCall(
                                "delegate",
                                "agent",
                                '{"description":"check","prompt":"task","subagent_type":"explore"}',
                            )
                        ],
                        done=True,
                        finish_reason="tool_calls",
                    )

        app = make_app(tmp_path, monkeypatch, Provider())
        async with app.run_test(size=(112, 32)) as pilot:
            await app.submit("delegate")
            await asyncio.wait_for(entered.wait(), 3)
            await pilot.press("escape")
            await wait_idle(app)
            (task,) = app._runtime.tasks.list()
            assert task.status == "running"
            await app.submit("second")
            await asyncio.wait_for(followup.wait(), 3)
            await pilot.press("ctrl+c")
            await wait_idle(app)
            assert task.status == "running"
            release.set()
            await app._runtime.tasks.wait(task)
            assert task.result == "sub result"
        archive = load_session(app._session)
        assert any(
            result.tool_call_id == "delegate"
            for message in archive.messages
            for result in message.tool_results
        )
        assert not archive.successful_turns

    asyncio.run(scenario())


def test_project_hook_binds_role_fingerprint_and_runs_read_only(tmp_path, monkeypatch):
    async def scenario():
        home = tmp_path / "home"
        role_file = put_role(tmp_path, "audit", "tools: [read_file, write_file]\n")
        put_hooks(
            tmp_path,
            [
                {
                    "name": "after",
                    "event": "Stop",
                    "action": {
                        "type": "subagent",
                        "agent_name": "audit",
                        "prompt": "inspect",
                    },
                }
            ],
        )
        hooks = HookEngine.load(tmp_path, home=home)

        class Provider(Scripted):
            async def stream(self, request):
                self.requests.append(request)
                request.mark_dispatched()
                yield StreamEvent(text="done", done=True, finish_reason="stop")

        provider = Provider()
        app = make_app(tmp_path, monkeypatch, provider, hooks)
        async with app.run_test(size=(112, 32)) as pilot:
            await app.submit("before grant")
            await wait_idle(app)
            assert len(provider.requests) == 1
            await app.submit("/hooks trust")
            await pilot.pause()
            await pilot.click("#confirm-apply")
            async with asyncio.timeout(3):
                while not hooks.subagents_authorized():
                    await asyncio.sleep(0.025)
            await app.submit("after grant")
            await wait_idle(app)
            (task,) = app._runtime.tasks.list()
            await app._runtime.tasks.wait(task)
            assert task.readonly and task.result == "done"
            child = next(
                request
                for request in provider.requests
                if request.purpose == "subagent"
            )
            assert {tool.name for tool in child.tools} == {"read_file"}
            role_file.write_text(
                role_file.read_text(encoding="utf-8") + "\nchanged", encoding="utf-8"
            )
            assert not hooks.subagents_authorized()
            await app.submit("after edit")
            await wait_idle(app)
            assert len(app._runtime.tasks.list()) == 1

    asyncio.run(scenario())


def test_foreground_escape_declines_pending_approval(tmp_path, monkeypatch):
    from zhisway.permission.engine import new_engine

    async def scenario():
        results = []

        class Provider(Scripted):
            async def stream(self, request):
                self.requests.append(request)
                request.mark_dispatched()
                if request.messages[-1].tool_results:
                    results.extend(request.messages[-1].tool_results)
                    yield StreamEvent(text="finished", done=True, finish_reason="stop")
                elif request.purpose == "subagent":
                    yield StreamEvent(
                        tool_calls=[
                            ToolCall(
                                "write",
                                "write_file",
                                '{"path":"no.txt","content":"bad"}',
                            )
                        ],
                        done=True,
                        finish_reason="tool_calls",
                    )
                else:
                    yield StreamEvent(
                        tool_calls=[
                            ToolCall(
                                "delegate",
                                "agent",
                                '{"description":"approval","prompt":"test","subagent_type":"general-purpose"}',
                            )
                        ],
                        done=True,
                        finish_reason="tool_calls",
                    )

        app = make_app(tmp_path, monkeypatch, Provider())
        app._permission_engine = new_engine(tmp_path, user_home=tmp_path / "home")
        async with app.run_test(size=(112, 32)) as pilot:
            await app.submit("no without approval")
            async with asyncio.timeout(3):
                while app._approval is None:
                    await asyncio.sleep(0.02)
            assert app._approval.task_id and app._foreground_task
            await pilot.press("escape")
            await wait_idle(app)
            assert results[0].tool_call_id == "write" and results[0].is_error
            assert not app._runtime.tasks.list()
            assert not (tmp_path / "no.txt").exists()

    asyncio.run(scenario())


def test_foreground_cancel_wins_when_esc_immediately_follows(tmp_path, monkeypatch):
    async def scenario():
        entered = asyncio.Event()

        class Provider(Scripted):
            async def stream(self, request):
                if request.purpose == "subagent":
                    entered.set()
                    await asyncio.Event().wait()
                else:
                    yield StreamEvent(
                        tool_calls=[
                            ToolCall(
                                "delegate",
                                "agent",
                                '{"description":"cancel","prompt":"task","subagent_type":"explore"}',
                            )
                        ],
                        done=True,
                        finish_reason="tool_calls",
                    )

        app = make_app(tmp_path, monkeypatch, Provider())
        async with app.run_test():
            await app.submit("cancel then escape")
            await asyncio.wait_for(entered.wait(), 3)
            task = app._foreground_task
            app.action_cancel_turn()
            app.action_cancel_or_dismiss_completion()
            await wait_idle(app)
            assert task.status == "cancelled"
            assert not app._runtime.tasks.list()

    asyncio.run(scenario())


def test_hook_authorization_invalidates_new_role_override(tmp_path, monkeypatch):
    home = tmp_path / "home"
    put_hooks(
        tmp_path,
        [
            {
                "name": "after",
                "event": "Stop",
                "action": {
                    "type": "subagent",
                    "agent_name": "explore",
                    "prompt": "inspect",
                },
            }
        ],
    )
    hooks = HookEngine.load(tmp_path, home=home)
    make_app(tmp_path, monkeypatch, Scripted(), hooks)
    hooks.trust.grant(hooks.config, hooks.subagent_binding())
    assert hooks.subagents_authorized()
    put_role(tmp_path, "explore", "tools: [read_file]\n")
    assert not hooks.subagents_authorized()


def test_hook_child_inherits_active_parent_tool_scope(tmp_path, monkeypatch):
    from zhisway.skills.service import SkillService

    async def scenario():
        home = tmp_path / "home"
        put_hooks(
            home,
            [
                {
                    "name": "after",
                    "event": "Stop",
                    "action": {
                        "type": "subagent",
                        "agent_name": "explore",
                        "prompt": "inspect",
                    },
                }
            ],
        )
        hooks = HookEngine.load(tmp_path, home=home)
        folder = tmp_path / ".zhisway/skills/limited"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            "---\nname: limited\ndescription: limits\nallowed_tools: [glob]\n---\ninspect\n",
            encoding="utf-8",
        )

        class Provider(Scripted):
            async def stream(self, request):
                self.requests.append(request)
                yield StreamEvent(text="done", done=True, finish_reason="stop")

        provider = Provider()
        monkeypatch.setattr(select, "new_provider", lambda *_args, **_kwargs: provider)
        tools = new_default_registry(tmp_path)
        skills = SkillService(tmp_path, tools, user_home=home)
        app = ZhiswayApp(
            [ProviderConfig("Fixture", "openai", "test-only", "fixture")],
            tools,
            session=SessionContext.create(tmp_path),
            skills=skills,
            hooks=hooks,
            catalog=Catalog.load(tmp_path, home=home),
        )
        async with app.run_test():
            await app.submit("/limited")
            await wait_idle(app)
            (task,) = app._runtime.tasks.list()
            await app._runtime.tasks.wait(task)
            assert {tool.name for tool in provider.requests[0].tools} >= {"glob"}
            assert "read_file" not in {tool.name for tool in provider.requests[0].tools}
            assert {tool.name for tool in provider.requests[-1].tools} == {"glob"}

    asyncio.run(scenario())
