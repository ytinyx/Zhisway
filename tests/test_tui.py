import asyncio
from io import StringIO

import pytest
from rich.console import Console
from test_agent import _calls, _ScriptProvider
from textual.widgets import OptionList, Static

from zhisway.agent import NOTICE_CANCELLED, Agent, ApprovalRequest
from zhisway.config import ProviderConfig
from zhisway.conversation import Conversation
from zhisway.llm import StreamEvent
from zhisway.permission import Decision, Mode, Outcome
from zhisway.permission.engine import new_engine
from zhisway.tool import new_default_registry
from zhisway.tui import select
from zhisway.tui.app import SessionState, ZhiswayApp


async def _wait_for_approval(app: ZhiswayApp) -> ApprovalRequest:
    async with asyncio.timeout(5):
        while app._approval is None:
            await asyncio.sleep(0.01)
    return app._approval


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
    ("keys", "allowed", "persistent"),
    [
        (("1",), True, False),
        (("2",), True, True),
        (("3",), False, False),
        (("down", "enter"), True, True),
        (("down", "up", "enter"), True, False),
    ],
)
def test_permission_menu_dispatch(tmp_path, monkeypatch, keys, allowed, persistent):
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
            await _wait_for_approval(app)
            assert task is not None
            assert app.query_one("#approval").display and not target.exists()
            assert app.query_one("#approval-options", OptionList).highlighted == 0
            await pilot.press(*keys)
            await asyncio.wait_for(task, 3)
            assert (
                app.state is SessionState.IDLE
                and not app.query_one("#approval").display
            )
            await pilot.press("ctrl+c")

    asyncio.run(check())
    assert target.exists() is allowed
    assert policy.local_path.exists() is persistent
    saved = new_engine(tmp_path, user_home=tmp_path / "home")
    assert (
        saved.check(Mode.DEFAULT, first.tool_calls[0])[0] is Decision.ALLOW
    ) is persistent


@pytest.mark.parametrize("key", ["escape", "ctrl+c"])
def test_permission_menu_cancel_keeps_the_same_session_usable(
    tmp_path, monkeypatch, key
):
    first = _calls("write", "write_file", {"path": "summary.txt", "content": "青禾"})
    provider = _ScriptProvider(
        [first], [StreamEvent(text="会话可继续"), StreamEvent(done=True)]
    )
    policy = new_engine(tmp_path, user_home=tmp_path / "home")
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
            approval = await _wait_for_approval(app)
            assert task is not None

            await pilot.press(key)
            await asyncio.wait_for(task, 3)

            assert app.state is SessionState.IDLE
            assert app._stream_task is None and app._approval is None
            assert approval.respond.cancelled()
            assert not app.query_one("#approval").display
            assert not (tmp_path / "summary.txt").exists()
            assert not policy.local_path.exists()

            await app.submit("会话还能继续吗？")
            resumed = app._stream_task
            assert resumed is not None
            await asyncio.wait_for(resumed, 3)
            messages, _ = provider.requests[1]
            assert [message.role for message in messages] == [
                "user",
                "assistant",
                "tool",
                "assistant",
                "user",
            ]
            (receipt,) = messages[2].tool_results
            assert receipt.tool_call_id == "write" and receipt.is_error
            assert messages[3].content == NOTICE_CANCELLED
            assert app.conv.messages()[-1].content == "会话可继续"
            await pilot.press("ctrl+c")

    asyncio.run(check())


def test_mode_cycle_keeps_loaded_rules(tmp_path, monkeypatch):
    policy = new_engine(tmp_path, user_home=tmp_path / "home")
    write = _calls("write", "write_file", {"path": "summary.txt", "content": "青禾"})
    provider = _ScriptProvider(
        [write], [StreamEvent(text="完成"), StreamEvent(done=True)]
    )
    monkeypatch.setattr(select, "new_provider", lambda _conf: provider)
    app = ZhiswayApp(
        [ProviderConfig("Stub", "openai", "placeholder", "stub")],
        new_default_registry(tmp_path),
        permission_engine=policy,
    )

    async def check():
        async with app.run_test(size=(60, 30)) as pilot:
            for mode, label in (
                (Mode.ACCEPT_EDITS, "acceptEdits"),
                (Mode.PLAN, "plan"),
                (Mode.BYPASS, "bypassPermissions"),
                (Mode.DEFAULT, "default"),
            ):
                await pilot.press("shift+tab")
                assert app.mode is mode and app._permission_engine is policy
                output = StringIO()
                Console(file=output, width=60, force_terminal=False).print(
                    app.query_one("#statusbar", Static).content
                )
                assert output.getvalue().split()[0] == label

            await pilot.press("shift+tab")
            await app.submit("把青禾写入摘要")
            task = app._stream_task
            assert task is not None
            await asyncio.wait_for(task, 3)
            assert app.mode is Mode.ACCEPT_EDITS
            assert (tmp_path / "summary.txt").read_text(encoding="utf-8") == "青禾"
            await pilot.press("ctrl+c")

    asyncio.run(check())


def test_configured_plan_mode_applies_to_the_first_tui_request(tmp_path, monkeypatch):
    config = tmp_path / ".zhisway" / "settings.yaml"
    config.parent.mkdir()
    config.write_text("default_mode: plan\n", encoding="utf-8")

    class PlanProvider(_ScriptProvider):
        async def stream(self, request):
            assert {tool.name for tool in request.tools} == {
                "read_file",
                "glob",
                "grep",
            }
            assert "当前是计划模式" in request.reminder and "/do" in request.reminder
            async for event in super().stream(request):
                yield event

    provider = PlanProvider([StreamEvent(text="计划完成"), StreamEvent(done=True)])
    monkeypatch.setattr(select, "new_provider", lambda _config: provider)
    app = ZhiswayApp(
        [ProviderConfig("Stub", "openai", "placeholder", "stub")],
        new_default_registry(tmp_path),
        permission_engine=new_engine(tmp_path, user_home=tmp_path / "home"),
    )

    async def check():
        async with app.run_test(size=(60, 30)) as pilot:
            assert app.mode is Mode.PLAN
            await app.submit("规划如何写入摘要")
            task = app._stream_task
            assert task is not None
            await asyncio.wait_for(task, 3)
            assert app.conv.messages()[-1].content == "计划完成"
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
    read = _calls("read-for-edit", "read_file", {"path": "summary.txt"})
    write = _calls(
        "write",
        "edit_file",
        {"path": "summary.txt", "old_string": "旧代号", "new_string": "青禾"},
    )
    provider = _ScriptProvider(
        [read], [write], [run_tests], [StreamEvent(text="完成"), StreamEvent(done=True)]
    )
    monkeypatch.setattr(select, "new_provider", lambda _conf: provider)
    app = ZhiswayApp(
        [ProviderConfig("Stub", "openai", "placeholder", "stub")],
        new_default_registry(tmp_path),
        permission_engine=policy,
    )

    async def check():
        async with app.run_test(size=(60, 30)) as pilot:
            await app.submit("读取并更新摘要，再运行这个项目的测试")
            approval = await _wait_for_approval(app)
            assert approval.name == "edit_file"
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
