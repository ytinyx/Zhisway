import asyncio
import json

import pytest
from test_context_runtime import _SUMMARY
from test_hook_config import put, rule
from test_hook_runtime import command

from zhisway.agent import NOTICE_CANCELLED, Agent
from zhisway.agent.runtime import SessionRuntime
from zhisway.compact.state import SessionContext
from zhisway.conversation import Conversation
from zhisway.hooks.engine import HookEngine
from zhisway.hooks.events import Event
from zhisway.llm import PromptTooLongError, ProviderError, StreamEvent, ToolCall
from zhisway.permission import Mode, Outcome
from zhisway.permission.engine import new_engine
from zhisway.skills.service import SkillService
from zhisway.tool import Result, new_default_registry


class Provider:
    model = "fixture"
    name = "test"

    def __init__(self, replies):
        self.requests = []
        self.replies = iter(replies)

    async def stream(self, request):
        self.requests.append(request)
        yield next(self.replies)


def test_approval_is_delivered_before_its_notification_action(tmp_path):
    fixture = tmp_path / "notice.py"
    marker = tmp_path / "approval-seen"
    fixture.write_text(
        "from pathlib import Path\nPath('approval-seen').touch()\n", encoding="utf-8"
    )
    _, _, _, agent = setup(
        tmp_path,
        [
            StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCall(
                        "approval-id",
                        "write_file",
                        '{"path":"output.txt","content":"ok"}',
                    ),
                ],
            ),
            StreamEvent(done=True, finish_reason="stop", text="done"),
        ],
        [
            rule(
                "notification",
                "Notification",
                action={"type": "shell", "command": command(fixture)},
            )
        ],
    )

    async def check():
        async for event in agent.run(Conversation(), "request approval"):
            if event.approval:
                assert not marker.exists()
                event.approval.respond.set_result(Outcome.ALLOW_ONCE)
        assert marker.exists() and (tmp_path / "output.txt").exists()

    asyncio.run(check())


@pytest.mark.parametrize("failed", [False, True])
def test_fork_uses_visible_session_background_and_notification(tmp_path, failed):
    home = tmp_path / "user"
    fixture = tmp_path / "child_hook.py"
    fixture.write_text(
        "from pathlib import Path\nimport time\ntime.sleep(.3)\nPath('after-fork').touch()\n",
        encoding="utf-8",
    )
    notification = tmp_path / "notify.py"
    notification.write_text(
        "import json,sys\nfrom pathlib import Path\n"
        "with Path('notices').open('a') as f: f.write(json.load(sys.stdin)['kind']+'\\n')\n",
        encoding="utf-8",
    )
    put(
        home,
        [
            rule(
                "format",
                "PostToolUse",
                action={"type": "shell", "command": command(fixture)},
                **{"async": True},
            ),
            rule(
                "notify",
                "Notification",
                action={"type": "shell", "command": command(notification)},
            ),
        ],
    )
    folder = tmp_path / ".zhisway/skills/fork-fixture"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: fork-fixture\ndescription: test\nmode: fork\nallowed_tools: [write_file]\n---\nwrite fixture",
        encoding="utf-8",
    )
    registry = new_default_registry(tmp_path)
    skills = SkillService(tmp_path, registry, user_home=home)
    skills.reload()
    provider = Provider(
        [
            StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCall(
                        "child-write",
                        "write_file",
                        '{"path":"child.txt","content":"yes"}',
                    ),
                ],
            ),
            StreamEvent(err=ProviderError("request"))
            if failed
            else StreamEvent(done=True, finish_reason="stop", text="done"),
        ]
    )
    runtime = SessionRuntime(SessionContext.create(tmp_path), 128000)
    worker = Agent(
        provider,
        registry,
        runtime=runtime,
        skills=skills,
        hooks=HookEngine.load(tmp_path, home=home),
    )

    async def check():
        async for _ in worker.run(
            Conversation(),
            "/fork-fixture",
            Mode.BYPASS,
            skill=skills.skill("fork-fixture"),
        ):
            pass
        assert (tmp_path / "child.txt").exists()
        await asyncio.gather(*runtime.hook_state.jobs)
        assert (tmp_path / "after-fork").exists()
        if failed:
            assert (tmp_path / "notices").read_text() == "stream_error\n"
        else:
            assert not (tmp_path / "notices").exists()

    asyncio.run(check())


def test_post_tool_use_keeps_real_result_with_cancellation_text(tmp_path, monkeypatch):
    replies = [
        StreamEvent(
            done=True,
            finish_reason="tool_calls",
            tool_calls=[ToolCall("read-id", "read_file", '{"path":"input.txt"}')],
        ),
        StreamEvent(done=True, finish_reason="stop", text="done"),
    ]
    (tmp_path / "input.txt").write_text("synthetic input", encoding="utf-8")
    _, _, provider, agent = setup(
        tmp_path, replies, [rule("post-synthetic", "PostToolUse")]
    )

    async def read(_arguments):
        return Result(NOTICE_CANCELLED)

    monkeypatch.setattr(agent._registry.get("read_file"), "execute", read)

    async def check():
        async for _ in agent.run(Conversation(), "run fixture", Mode.BYPASS):
            pass
        result = provider.requests[-1].messages[-1].tool_results[0]
        assert result.content == NOTICE_CANCELLED and not result.is_error
        assert "post-synthetic" in provider.requests[-1].reminder

    asyncio.run(check())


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


@pytest.mark.parametrize("trigger", ["auto", "emergency", "manual"])
def test_compaction_hook_boundaries_and_retry_reminders(tmp_path, trigger):
    summary = StreamEvent(text=_SUMMARY, done=True, finish_reason="stop")
    success = StreamEvent(text="ok", done=True, finish_reason="stop")
    replies = [summary, success]
    if trigger == "emergency":
        replies.insert(0, StreamEvent(err=PromptTooLongError()))
    rules = [
        rule("before-compact", "PreCompact"),
        rule("after-compact", "PostCompact"),
        rule("before-request", "PreUserMessage"),
    ]
    _, runtime, provider, agent = setup(tmp_path, replies, rules, window=100_000)
    conversation = Conversation()
    for index in range(9):
        conversation.add_user(f"previous task {index}")
        conversation.add_assistant("x" * 8000)
    if trigger == "auto":
        runtime.anchor = 67_000
        runtime.anchor_len = conversation.length()
    runtime.hook_state.waiting.pending.append((0, "session-marker"))
    dispatch = agent._hooks.dispatch
    calls = []

    async def observe(event, state, scope, session_id, mode, **fields):
        if event in (Event.PRE_COMPACT, Event.POST_COMPACT, Event.PRE_USER_MESSAGE):
            calls.append((event, fields, len(provider.requests)))
        return await dispatch(event, state, scope, session_id, mode, **fields)

    agent._hooks.dispatch = observe

    async def check():
        if trigger == "manual":
            async for _ in agent.run_force_compact(conversation, Mode.DEFAULT):
                pass
        events = [event async for event in agent.run(conversation, "question")]
        assert events[-1].outcome == "success"
        compact = [
            call for call in calls if call[0] in (Event.PRE_COMPACT, Event.POST_COMPACT)
        ]
        assert [item[0] for item in compact] == [Event.PRE_COMPACT, Event.POST_COMPACT]
        assert [item[1]["trigger"] for item in compact] == [trigger, trigger]
        first_request_count = int(trigger == "emergency")
        assert [item[2] for item in compact] == [
            first_request_count,
            first_request_count + 1,
        ]
        assert compact[-1][1]["outcome"] == "success"
        assert compact[-1][1]["after_tokens"] < compact[-1][1]["before_tokens"]
        before_request = [
            fields["attempt"]
            for event, fields, _ in calls
            if event is Event.PRE_USER_MESSAGE
        ]
        assert before_request == ([1, 2] if trigger == "emergency" else [1])
        for attempt in [
            request for request in provider.requests if request.purpose == "chat"
        ]:
            assert attempt.reminder.count("session-marker") == 1
            assert attempt.reminder.count("before-request") == 1
        chat = provider.requests[-1]
        assert "before-compact" in chat.reminder and "after-compact" in chat.reminder
        assert "session-marker" not in repr(conversation.messages())

    asyncio.run(check())


def test_large_reminders_contribute_to_auto_compaction(tmp_path):
    rules = [
        rule(
            f"note-{index}",
            "PreUserMessage",
            action={"type": "prompt", "text": "x" * 16380},
        )
        for index in range(6)
    ]
    _, _, provider, agent = setup(
        tmp_path,
        [
            StreamEvent(text=_SUMMARY, done=True, finish_reason="stop"),
            StreamEvent(text="ok", done=True, finish_reason="stop"),
        ],
        rules,
        window=60_000,
    )
    conversation = Conversation()
    for index in range(9):
        conversation.add_user(f"previous task {index}")
        conversation.add_assistant("x" * 1000)

    async def check():
        events = [event async for event in agent.run(conversation, "question")]
        assert any(event.compact for event in events)
        assert events[-1].outcome == "success"
        assert provider.requests[-1].reminder.count("x") > 65_536

    asyncio.run(check())
