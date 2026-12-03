import asyncio
import json

import pytest
from test_commands_tui import displayed, make_app
from test_hook_config import put, rule
from test_hook_runtime import command

from zhisway.agent import Agent
from zhisway.hooks.engine import HookEngine
from zhisway.llm import StreamEvent
from zhisway.permission import Mode
from zhisway.session.writer import archive_path
from zhisway.tui.app import ChatInput, SessionState
from zhisway.tui.dialogs import ConfirmAction


async def wait_idle(app):
    async with asyncio.timeout(4):
        while app.state is not SessionState.IDLE:
            await asyncio.sleep(0.02)


def test_late_cancel_at_submission_cleanup_keeps_draft(tmp_path, monkeypatch):
    home = tmp_path / "home"
    put(home, [rule("reminder", "UserPromptSubmit")])
    app, provider, _ = make_app(
        tmp_path, monkeypatch, hooks=HookEngine.load(tmp_path, home=home)
    )
    gather = asyncio.gather
    cancelled = []

    def cancel_at_cleanup(*tasks, **kwargs):
        if app.state is SessionState.SUBMITTING and len(tasks) == 2 and not cancelled:
            cancelled.append(True)
            app.action_cancel_turn()
        return gather(*tasks, **kwargs)

    monkeypatch.setattr(asyncio, "gather", cancel_at_cleanup)

    async def scenario():
        async with app.run_test():
            box = app.query_one("#input", ChatInput)
            box.load_text("remain in the input")
            await app.submit(box.text)
            await wait_idle(app)
            assert cancelled
            assert box.text == "remain in the input" and not provider.requests
            assert not app._runtime.hook_state.waiting.pending

    asyncio.run(scenario())


def test_cancelled_turn_drops_accepted_submission_notes(tmp_path, monkeypatch):
    home = tmp_path / "home"
    put(
        home,
        [
            rule(
                "submission-only",
                "UserPromptSubmit",
                **{
                    "if": {
                        "all_of": [
                            {
                                "field": "prompt",
                                "match": {"type": "exact", "value": "first prompt"},
                            }
                        ],
                    }
                },
            )
        ],
    )
    app, provider, _ = make_app(
        tmp_path, monkeypatch, hooks=HookEngine.load(tmp_path, home=home)
    )
    entered = asyncio.Event()
    original = Agent._request_system

    async def delay_first(agent, cancel):
        if not entered.is_set():
            entered.set()
            await app._turn_cancel.wait()
        return await original(agent, cancel)

    monkeypatch.setattr(Agent, "_request_system", delay_first)

    async def scenario():
        async with app.run_test():
            await app.submit("first prompt")
            await asyncio.wait_for(entered.wait(), 3)
            app.action_cancel_turn()
            await wait_idle(app)
            assert not provider.requests
            await app.submit("independent prompt")
            await wait_idle(app)
            assert len(provider.requests) == 1
            assert "submission-only" not in provider.requests[0].reminder

    asyncio.run(scenario())


def test_submit_refusal_and_cancel_keep_draft_without_model_or_archive(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    script = tmp_path / "check.py"
    script.write_text(
        "import json,sys,time\ntext=json.load(sys.stdin)['prompt']\n"
        "if text=='slow': time.sleep(5)\n"
        "print('blocked fixture',file=sys.stderr)\nraise SystemExit(2)\n",
        encoding="utf-8",
    )
    put(
        home,
        [
            rule(
                "gate",
                "UserPromptSubmit",
                action={"type": "shell", "command": command(script)},
            )
        ],
    )
    app, provider, session = make_app(
        tmp_path, monkeypatch, hooks=HookEngine.load(tmp_path, home=home)
    )

    async def scenario():
        async with app.run_test(size=(90, 26)) as pilot:
            box = app.query_one("#input", ChatInput)
            log = archive_path(session)
            before = log.read_bytes() if log.exists() else b""
            box.load_text("hold input")
            await app.submit("hold input")
            await wait_idle(app)
            assert "blocked fixture" in displayed(app)
            assert box.text == "hold input" and box.has_focus and not provider.requests
            box.load_text("slow")
            await app.submit("slow")
            await pilot.press("escape")
            await wait_idle(app)
            assert box.text == "slow" and not provider.requests
            assert (log.read_bytes() if log.exists() else b"") == before

    asyncio.run(scenario())


def test_terminal_authorization_can_be_granted_then_revoked(tmp_path, monkeypatch):
    home = tmp_path / "home"
    put(home, [rule("first", "SessionStart")])
    put(tmp_path, [rule("shell", action={"type": "shell", "command": "echo check"})])
    engine = HookEngine.load(tmp_path, home=home)
    app, provider, _ = make_app(tmp_path, monkeypatch, hooks=engine)

    async def scenario():
        async with app.run_test(size=(90, 26)) as pilot:
            await app.submit("/hooks")
            assert "待授权" in displayed(app)
            details = engine.describe()
            assert details.index("first") < details.index("shell")
            assert details.index(str(home / ".zhisway/hooks.yaml")) < details.index(
                str(tmp_path / ".zhisway/hooks.yaml")
            )
            await app.submit("/hooks trust")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmAction)
            await pilot.click("#confirm-apply")
            for _ in range(50):
                if engine.trust.authorized(engine.config):
                    break
                await asyncio.sleep(0.03)
            assert engine.trust.authorized(engine.config)
            await app.submit("/hooks revoke")
            assert not engine.trust.authorized(engine.config)
            assert not provider.requests

    asyncio.run(scenario())


@pytest.mark.parametrize("command_name", ["/plan", "/hooks revoke"])
def test_terminal_plan_and_revoke_stop_running_project_actions(
    tmp_path, monkeypatch, command_name
):
    script = tmp_path / "background.py"
    script.write_text(
        "from pathlib import Path\nimport time\n"
        "Path('started').touch()\ntime.sleep(8)\nPath('late').touch()\n",
        encoding="utf-8",
    )
    put(
        tmp_path,
        [
            rule(
                "async-notify",
                "Stop",
                action={"type": "shell", "command": command(script)},
                **{"async": True},
            )
        ],
    )
    engine = HookEngine.load(tmp_path, home=tmp_path / "home")
    engine.trust.grant(engine.config)
    app, provider, _ = make_app(tmp_path, monkeypatch, hooks=engine)

    async def finish_naturally(request):
        provider.requests.append(request)
        yield StreamEvent(text="done", finish_reason="stop", done=True)

    monkeypatch.setattr(provider, "stream", finish_naturally)

    async def scenario():
        async with app.run_test():
            await app.submit("start continuous action")
            async with asyncio.timeout(4):
                while not (tmp_path / "started").exists():
                    await asyncio.sleep(0.02)
            await wait_idle(app)
            assert app._runtime.hook_state.jobs
            jobs = tuple(app._runtime.hook_state.jobs)
            await app.submit(command_name)
            assert not app._runtime.hook_state.jobs
            assert all(job.cancelled() for job in jobs)
            if command_name == "/plan":
                assert app.mode is Mode.PLAN
            else:
                assert not engine.trust.authorized(engine.config)
            (tmp_path / "started").unlink()
            await app.submit("a second chat")
            await wait_idle(app)
            assert len(provider.requests) == 2
            assert not app._runtime.hook_state.jobs
            assert not (tmp_path / "started").exists()
            assert not (tmp_path / "late").exists()

    asyncio.run(scenario())


def test_new_and_resume_and_exit_use_distinct_session_events(tmp_path, monkeypatch):
    home = tmp_path / "home"
    script = tmp_path / "timeline.py"
    script.write_text(
        "import sys\nfrom pathlib import Path\n"
        "with Path('timeline').open('a') as f: f.write(sys.stdin.readline())\n",
        encoding="utf-8",
    )
    put(
        home,
        [
            rule(
                event.lower(),
                event,
                action={"type": "shell", "command": command(script)},
                only_once=True,
            )
            for event in ("SessionStart", "SessionEnd", "SessionResume")
        ]
        + [rule("request-once", "PreUserMessage", only_once=True)],
    )
    app, provider, original = make_app(
        tmp_path, monkeypatch, hooks=HookEngine.load(tmp_path, home=home)
    )

    async def scenario():
        async with app.run_test(size=(90, 26)):
            await app.submit("durable question")
            await wait_idle(app)
            await app.submit("same session")
            await wait_idle(app)
            await app.submit("/clear")
            second = app._session.session_id
            await app.submit("second session")
            await wait_idle(app)
            await app.submit(f"/session resume {original.session_id}")
            await wait_idle(app)
            assert app._session.session_id == original.session_id
            await app.submit("restored session")
            await wait_idle(app)
            assert [
                "request-once" in request.reminder for request in provider.requests
            ] == [True, False, True, True]
        timeline = [
            json.loads(line)
            for line in (tmp_path / "timeline").read_text().splitlines()
        ]
        assert [(item["event"], item["session_id"]) for item in timeline] == [
            ("SessionStart", original.session_id),
            ("SessionEnd", original.session_id),
            ("SessionStart", second),
            ("SessionEnd", second),
            ("SessionResume", original.session_id),
            ("SessionEnd", original.session_id),
        ]

    asyncio.run(scenario())
