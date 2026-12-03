import asyncio
import json

from zhisway.agent import Agent
from zhisway.agent.runtime import SessionRuntime
from zhisway.compact.state import SessionContext
from zhisway.llm import Message, StreamEvent, ToolCall
from zhisway.permission import Decision, Mode
from zhisway.permission.engine import new_engine
from zhisway.tool import new_default_registry


class Scripted:
    name = model = "fixture"

    def __init__(self, *events):
        self.events = list(events)
        self.requests = []

    async def stream(self, request):
        self.requests.append(request)
        yield self.events.pop(0)

    async def aclose(self):
        pass


def test_fork_repairs_pending_and_reserves_ids(tmp_path):
    from zhisway.subagent.definition import Role
    from zhisway.subagent.fork import fork_messages
    from zhisway.subagent.runner import ChildRunner
    from zhisway.subagent.tasks import TaskManager

    call = ToolCall("parent-call", "read_file", '{"path":"source.txt"}')
    shared = [Message("user", "history"), Message("assistant", tool_calls=[call])]
    messages = fork_messages(shared)
    assert len(shared) == 2
    assert messages[-1].tool_results[0].tool_call_id == call.id
    tool_reuse = StreamEvent(tool_calls=[call], done=True, finish_reason="tool_calls")
    provider = Scripted(tool_reuse)
    runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
    parent = Agent(provider, new_default_registry(tmp_path), runtime=runtime)
    role = Role("fork", "Fork", "", "builtin")
    worker = ChildRunner(parent, role, Mode.DEFAULT, messages=messages, fork=True)

    async def scenario():
        manager = TaskManager()
        task = manager.start("fork", worker, "work", background=True)
        await manager.wait(task)
        assert task.status == "failed" and len(provider.requests) == 1
        assert "<fork_boilerplate>" in provider.requests[0].messages[-1].content
        assert len(shared) == 2
        await manager.close()

    asyncio.run(scenario())


def test_approved_role_does_not_override_explicit_rules(tmp_path):
    folder = tmp_path / ".zhisway"
    folder.mkdir()
    (folder / "settings.yaml").write_text(
        "permissions:\n  ask: ['Bash(echo confirm)']\n  deny: ['Bash(echo deny)']\n",
        encoding="utf-8",
    )
    engine = new_engine(tmp_path, user_home=tmp_path / "home")

    def check(command):
        return engine.check(
            Mode.DEFAULT,
            ToolCall("one", "bash", json.dumps({"command": command})),
            allow_unmatched=True,
        )[0]

    assert check("echo fallback") is Decision.ALLOW
    assert check("echo confirm") is Decision.ASK
    assert check("echo deny") is Decision.DENY


def test_role_prompt_does_not_grow_between_requests(tmp_path):
    from zhisway.skills.service import SkillService
    from zhisway.subagent.definition import Role
    from zhisway.subagent.runner import ChildRunner
    from zhisway.subagent.tasks import TaskManager

    (tmp_path / "actual.txt").write_text("fixture", encoding="utf-8")
    rounds = [
        StreamEvent(
            done=True,
            finish_reason="tool_calls",
            tool_calls=[
                ToolCall(f"tool-{index}", "read_file", '{"path":"actual.txt"}')
            ],
        )
        for index in range(2)
    ]
    provider = Scripted(
        *rounds, StreamEvent(text="done", done=True, finish_reason="stop")
    )
    registry = new_default_registry(tmp_path)
    skills = SkillService(tmp_path, registry, user_home=tmp_path / "home")
    runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
    parent = Agent(provider, registry, runtime=runtime, skills=skills)
    role = Role("reader", "Read", "ROLE_TEXT_FIXTURE", "user")

    async def scenario():
        manager = TaskManager()
        runner = ChildRunner(parent, role, Mode.DEFAULT)
        task = manager.start("work", runner, "read", cleanup=runner.close)
        await manager.wait(task)
        assert task.status == "completed"
        assert [
            request.system.environment.count("ROLE_TEXT_FIXTURE")
            for request in provider.requests
        ] == [1, 1, 1]
        await manager.close()

    asyncio.run(scenario())


def test_role_turn_limit_produces_failed_background_notice(tmp_path):
    from zhisway.subagent.definition import Role
    from zhisway.subagent.runner import ChildRunner
    from zhisway.subagent.tasks import TaskManager

    (tmp_path / "real.txt").write_text("fixture", encoding="utf-8")
    provider = Scripted(
        StreamEvent(
            text="partial progress",
            done=True,
            finish_reason="tool_calls",
            tool_calls=[ToolCall("read", "read_file", '{"path":"real.txt"}')],
        )
    )
    parent = Agent(
        provider,
        new_default_registry(tmp_path),
        runtime=SessionRuntime(SessionContext.create(tmp_path), 128_000),
    )

    async def scenario():
        manager = TaskManager()
        role = Role("reader", "Read", "Keep it brief.", "user", max_turns=1)
        worker = ChildRunner(parent, role, Mode.PLAN)
        task = manager.start(
            "bounded", worker, "read", background=True, cleanup=worker.close
        )
        await manager.wait(task)
        assert len(provider.requests) == 1 and task.status == "failed"
        assert "partial progress" in task.error
        assert '"status": "failed"' in manager.notices.select(4096)[0].text
        await manager.close()

    asyncio.run(scenario())
