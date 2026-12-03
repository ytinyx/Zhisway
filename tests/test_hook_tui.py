import asyncio
import json

from test_commands_tui import displayed, make_app
from test_hook_config import put, rule
from test_hook_runtime import command

from zhisway.hooks.engine import HookEngine
from zhisway.session.writer import archive_path
from zhisway.tui.app import ChatInput, SessionState
from zhisway.tui.dialogs import ConfirmAction


async def wait_idle(app):
    async with asyncio.timeout(4):
        while app.state is not SessionState.IDLE:
            await asyncio.sleep(0.02)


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
    put(tmp_path, [rule("shell", action={"type": "shell", "command": "echo check"})])
    engine = HookEngine.load(tmp_path, home=tmp_path / "home")
    app, provider, _ = make_app(tmp_path, monkeypatch, hooks=engine)

    async def scenario():
        async with app.run_test(size=(90, 26)) as pilot:
            await app.submit("/hooks")
            assert "待授权" in displayed(app)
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
            )
            for event in ("SessionStart", "SessionEnd", "SessionResume")
        ],
    )
    app, provider, original = make_app(
        tmp_path, monkeypatch, hooks=HookEngine.load(tmp_path, home=home)
    )

    async def scenario():
        async with app.run_test(size=(90, 26)):
            await app.submit("durable question")
            await wait_idle(app)
            await app.submit("/clear")
            second = app._session.session_id
            await app.submit(f"/session resume {original.session_id}")
            await wait_idle(app)
            assert app._session.session_id == original.session_id
            assert len(provider.requests) == 1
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
