import asyncio

import pytest
from test_agent import _calls, _ScriptProvider

from zhisway.agent import NOTICE_CANCELLED, Agent
from zhisway.config import ProviderConfig
from zhisway.conversation import Conversation
from zhisway.llm import StreamEvent
from zhisway.permission import Decision, Mode, Outcome
from zhisway.permission.engine import new_engine
from zhisway.tool import new_default_registry
from zhisway.tui import select
from zhisway.tui.app import SessionState, ZhiswayApp


def test_agent_permission_rejects_without_losing_call_order(tmp_path):
    (tmp_path / "read.txt").write_text("青禾", encoding="utf-8")
    write = _calls("write", "write_file", {"path": "blocked.txt", "content": "青禾"})
    read = _calls("read", "read_file", {"path": "read.txt"})
    first = StreamEvent(
        done=True,
        finish_reason="tool_calls",
        tool_calls=write.tool_calls + read.tool_calls,
    )
    provider = _ScriptProvider(
        [first], [StreamEvent(text="完成"), StreamEvent(done=True)]
    )
    policy = new_engine(tmp_path, user_home=tmp_path / "home")
    agent = Agent(provider, new_default_registry(tmp_path), permission_engine=policy)
    conv = Conversation()

    async def run():
        async for event in agent.run(conv, "试做"):
            if event.approval:
                assert not (tmp_path / "blocked.txt").exists()
                event.approval.respond.set_result(Outcome.DENY_ONCE)

    asyncio.run(run())
    results = conv.messages()[-2].tool_results
    assert [entry.tool_call_id for entry in results] == ["write", "read"]
    assert results[0].is_error and not results[1].is_error
    assert not (tmp_path / "blocked.txt").exists()


@pytest.mark.parametrize(
    ("key", "allowed", "persistent"),
    [
        ("1", True, False),
        ("2", True, True),
        ("3", False, False),
        ("escape", False, False),
    ],
)
def test_permission_menu_dispatch_and_cancel(
    tmp_path, monkeypatch, key, allowed, persistent
):
    target = tmp_path / "summary.txt"
    policy = new_engine(tmp_path, user_home=tmp_path / "home")
    first = _calls("write", "write_file", {"path": "summary.txt", "content": "青禾"})
    provider = _ScriptProvider(
        [first], [StreamEvent(text="完成"), StreamEvent(done=True)]
    )
    monkeypatch.setattr(select, "new_provider", lambda _config: provider)
    app = ZhiswayApp(
        [ProviderConfig("Stub", "openai", "placeholder", "stub")],
        new_default_registry(tmp_path),
        permission_engine=policy,
    )

    async def check():
        async with app.run_test(size=(60, 30)) as pilot:
            await app.submit("写入试验")
            task = app._stream_task
            async with asyncio.timeout(5):
                while app._approval is None:
                    await asyncio.sleep(0.01)
            assert app.query_one("#approval").display and not target.exists()
            await pilot.press(key)
            await asyncio.wait_for(task, 3)
            assert (
                app.state is SessionState.IDLE
                and not app.query_one("#approval").display
            )
            if key == "escape":
                assert app.conv.messages()[-1].content == NOTICE_CANCELLED
            await pilot.press("ctrl+c")

    asyncio.run(check())
    assert target.exists() is allowed
    assert policy.local_path.exists() is persistent
    saved = new_engine(tmp_path, user_home=tmp_path / "home")
    assert (
        saved.check(Mode.DEFAULT, first.tool_calls[0])[0] is Decision.ALLOW
    ) is persistent


def test_mode_cycle_keeps_loaded_rules(tmp_path, monkeypatch):
    policy = new_engine(tmp_path, user_home=tmp_path / "home")
    provider = _ScriptProvider()
    monkeypatch.setattr(select, "new_provider", lambda _conf: provider)
    app = ZhiswayApp(
        [ProviderConfig("Stub", "openai", "placeholder", "stub")],
        new_default_registry(tmp_path),
        permission_engine=policy,
    )

    async def check():
        async with app.run_test(size=(60, 30)) as pilot:
            for mode in (Mode.ACCEPT_EDITS, Mode.PLAN, Mode.BYPASS, Mode.DEFAULT):
                await pilot.press("shift+tab")
                assert app.mode is mode and app._permission_engine is policy

            await pilot.press("ctrl+c")

    asyncio.run(check())


def test_single_file_and_configured_test_command(tmp_path, monkeypatch):
    import os
    import shlex
    import subprocess
    import sys

    program = [sys.executable, "-m", "unittest", "test_qinghe"]
    command = (
        subprocess.list2cmdline(program) if os.name == "nt" else shlex.join(program)
    )
    (tmp_path / "test_qinghe.py").write_text(
        "import unittest\nfrom pathlib import Path\n"
        "class TestFile(unittest.TestCase):\n"
        "    def test_summary(self):\n"
        "        self.assertEqual(Path('summary.txt').read_text(encoding='utf-8'), '青禾')\n",
        encoding="utf-8",
    )
    policy = new_engine(tmp_path, user_home=tmp_path / "home")
    run_tests = _calls("test", "bash", {"command": command})
    policy.persist_local_allow(run_tests.tool_calls[0])
    (tmp_path / "summary.txt").write_text("旧代号", encoding="utf-8")
    write = _calls(
        "write",
        "edit_file",
        {"path": "summary.txt", "old_string": "旧代号", "new_string": "青禾"},
    )
    provider = _ScriptProvider(
        [write], [run_tests], [StreamEvent(text="完成"), StreamEvent(done=True)]
    )
    monkeypatch.setattr(select, "new_provider", lambda _conf: provider)
    app = ZhiswayApp(
        [ProviderConfig("Stub", "openai", "placeholder", "stub")],
        new_default_registry(tmp_path),
        permission_engine=policy,
    )

    async def check():
        async with app.run_test(size=(60, 30)) as pilot:
            await app.submit("写摘要，再运行这个项目的测试")
            async with asyncio.timeout(5):
                while app._approval is None:
                    await asyncio.sleep(0.01)
            assert app._approval.name == "edit_file"
            assert (tmp_path / "summary.txt").read_text(encoding="utf-8") == "旧代号"
            await pilot.press("enter")
            if app._stream_task is not None:
                await asyncio.wait_for(app._stream_task, 6)
            assert app._approval is None
            history = app.conv.messages()
            assert "exit_code: 0" in history[-2].tool_results[0].content
            assert "Ran 1 test" in history[-2].tool_results[0].content
            await pilot.press("ctrl+c")

    asyncio.run(check())
    assert (tmp_path / "summary.txt").read_text(encoding="utf-8") == "青禾"
