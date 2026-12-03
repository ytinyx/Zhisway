import asyncio
import json

from test_hook_config import put, rule
from test_hook_runtime import command

from zhisway.agent import Agent
from zhisway.agent.runtime import SessionRuntime
from zhisway.compact.state import SessionContext
from zhisway.conversation import Conversation
from zhisway.hooks.engine import HookEngine
from zhisway.hooks.events import Event
from zhisway.llm import ProviderError, StreamEvent, ToolCall
from zhisway.permission import Mode
from zhisway.permission.engine import new_engine
from zhisway.tool import new_default_registry


class Provider:
    model = "fixture"
    name = "test"

    def __init__(self, replies):
        self.requests = []
        self.replies = iter(replies)

    async def stream(self, request):
        self.requests.append(request)
        yield next(self.replies)


def setup(root, replies, rules, window=128_000):
    home = root / "user"
    put(home, rules)
    hooks = HookEngine.load(root, home=home)
    runtime = SessionRuntime(SessionContext.create(root), window)
    provider = Provider(replies)
    worker = Agent(
        provider,
        new_default_registry(root),
        runtime=runtime,
        permission_engine=new_engine(root, user_home=home),
        hooks=hooks,
    )
    return hooks, runtime, provider, worker


def test_pre_refusal_returns_matching_id_and_permitted_file_is_written(tmp_path):
    fixture = tmp_path / "guard.py"
    fixture.write_text(
        "import json,sys\np=json.load(sys.stdin)\n"
        "if p['tool_input']['path']=='blocked.txt':\n"
        " print('protected path',file=sys.stderr)\n raise SystemExit(2)\n",
        encoding="utf-8",
    )
    rules = [
        rule(
            "guard", "PreToolUse", action={"type": "shell", "command": command(fixture)}
        ),
        rule(
            "post-note", "PostToolUse", action={"type": "prompt", "text": "POST-MARK"}
        ),
    ]
    replies = [
        StreamEvent(
            done=True,
            finish_reason="tool_calls",
            tool_calls=[
                ToolCall(
                    "blocked-id", "write_file", '{"path":"blocked.txt","content":"bad"}'
                ),
                ToolCall(
                    "ok-id", "write_file", '{"path":"safe.txt","content":"written"}'
                ),
            ],
        ),
        StreamEvent(done=True, finish_reason="stop", text="done"),
    ]
    _, _, provider, agent = setup(tmp_path, replies, rules)

    async def check():
        events = [
            event
            async for event in agent.run(Conversation(), "run fixture", Mode.BYPASS)
        ]
        assert events[-1].done and events[-1].outcome == "success"
        results = provider.requests[-1].messages[-1].tool_results
        assert [(item.tool_call_id, item.is_error) for item in results] == [
            ("blocked-id", True),
            ("ok-id", False),
        ]
        assert "[hook guard] protected path" in results[0].content
        assert provider.requests[-1].reminder.count("POST-MARK") == 2
        assert not (tmp_path / "blocked.txt").exists()
        assert (tmp_path / "safe.txt").read_text() == "written"

    asyncio.run(check())


def test_reminders_enter_budget_order_and_stop_only_natural(tmp_path):
    fixture = tmp_path / "notify.py"
    fixture.write_text(
        "from pathlib import Path\nimport sys\n"
        "with Path('events.jsonl').open('a') as f: f.write(sys.stdin.readline())\n",
        encoding="utf-8",
    )
    rules = [
        rule(
            "before", "PreUserMessage", action={"type": "prompt", "text": "ITER-MARK"}
        ),
        rule("stop", "Stop", action={"type": "shell", "command": command(fixture)}),
        rule(
            "error",
            "Notification",
            action={"type": "shell", "command": command(fixture)},
        ),
    ]
    _, runtime, provider, agent = setup(
        tmp_path,
        [
            StreamEvent(done=True, finish_reason="stop", text="plan"),
            StreamEvent(done=True, finish_reason="stop", text="done"),
            StreamEvent(err=ProviderError("request")),
        ],
        rules,
    )
    runtime.hook_state.waiting.pending.append((0, "START-MARK"))

    async def check():
        conversation = Conversation()
        for mode in (Mode.PLAN, Mode.DEFAULT, Mode.DEFAULT):
            async for _ in agent.run(conversation, "question", mode):
                pass
        reminder = provider.requests[0].reminder
        assert (
            reminder.index("计划模式")
            < reminder.index("START-MARK")
            < reminder.index("ITER-MARK")
        )
        assert "START-MARK" not in provider.requests[1].reminder
        calls = [
            json.loads(line)
            for line in (tmp_path / "events.jsonl").read_text().splitlines()
        ]
        assert [call["event"] for call in calls] == [
            str(Event.STOP),
            str(Event.NOTIFICATION),
        ]
        assert calls[1]["kind"] == "stream_error"

    asyncio.run(check())


def test_real_compaction_attempts_error_and_balanced_events(tmp_path):
    fixture = tmp_path / "notify.py"
    fixture.write_text(
        "from pathlib import Path\nimport sys\n"
        "with Path('events.jsonl').open('a') as f: f.write(sys.stdin.readline())\n",
        encoding="utf-8",
    )
    hooks = [
        rule(
            "pre", "PreCompact", action={"type": "shell", "command": command(fixture)}
        ),
        rule(
            "post", "PostCompact", action={"type": "shell", "command": command(fixture)}
        ),
    ]
    _, _, _, agent = setup(
        tmp_path,
        [
            StreamEvent(text="ordinary", done=True, finish_reason="stop"),
            StreamEvent(err=ProviderError("request")),
        ],
        hooks,
    )

    async def check():
        conversation = Conversation()
        async for _ in agent.run(conversation, "small", Mode.DEFAULT):
            pass
        assert not (tmp_path / "events.jsonl").exists()
        async for _ in agent.run_force_compact(conversation, Mode.DEFAULT):
            pass
        calls = [
            json.loads(line)
            for line in (tmp_path / "events.jsonl").read_text().splitlines()
        ]
        assert [call["event"] for call in calls] == ["PreCompact", "PostCompact"]
        assert [call["trigger"] for call in calls] == ["manual", "manual"]
        assert calls[-1]["outcome"] == "error"

    asyncio.run(check())
