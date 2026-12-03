import asyncio
import json
import multiprocessing
import os
from pathlib import Path
from threading import Event
from time import time
from unittest.mock import patch

import pytest
from test_context_runtime import _SUMMARY
from textual.widgets import OptionList, RichLog

from zhisway import cli
from zhisway.config import ProviderConfig
from zhisway.llm import Message, StreamEvent, ToolCall
from zhisway.llm.call_log import ModelCallLog
from zhisway.session import (
    Record,
    SessionContext,
    SessionWriter,
    list_sessions,
    load_session,
)
from zhisway.tool import new_default_registry
from zhisway.tui import app as tui_app
from zhisway.tui import select
from zhisway.tui.app import ChatInput, SessionState


class Model:
    name = model = "fixture"

    def __init__(self):
        self.requests = []
        self.pause = None
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = False
        self.summary = _SUMMARY

    async def stream(self, request):
        self.requests.append(request)
        if request.purpose == self.pause:
            self.entered.set()
            await self.release.wait()
        if request.purpose == "compact":
            yield StreamEvent(text=self.summary)
        elif request.purpose == "extract":
            yield StreamEvent(text="[]")
        elif request.messages[-1].content == "write":
            yield StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCall(
                        "write1", "write_file", '{"path":"note.txt","content":"test"}'
                    )
                ],
            )
            return
        else:
            yield StreamEvent(text="答复完成")
        yield StreamEvent(done=True, finish_reason="stop")

    async def aclose(self):
        self.closed = True


@pytest.fixture
def fixture_app(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    (project / "ZHISWAY.md").write_text("项目指令青禾", encoding="utf8")
    model = Model()
    monkeypatch.setattr(select, "new_provider", lambda *_a, **_kw: model)
    log = ModelCallLog(project)
    config = ProviderConfig(
        "fixture", "openai", "private-fixture-key", "fixture", context_window=100_000
    )
    app = cli._app([config], project, log, new_default_registry(project))
    yield project, model, app
    log.close()


def visible(app):
    return "".join(line.text for line in app.query_one("#log", RichLog).lines)


async def archived(project, title, *, damaged=False, age=0, large=False):
    session = SessionContext.create(project)
    writer = SessionWriter.open(session)
    ts = int(time()) - age
    records = [Message("user", title), Message("assistant", "旧答复")]
    if large:
        for i in range(12):
            records.extend(
                [Message("user", f"历史问题{i}"), Message("assistant", "x" * 21_000)]
            )
    if damaged:
        records.append(
            Message("assistant", tool_calls=[ToolCall("old", "read_file", "{}")])
        )
    for message in records:
        await writer.append_async(
            Record("message", message, turn_id="old-turn", ts=ts, model="old-model")
        )
    await writer.aclose()
    return session


async def command(app, pilot, text):
    app.query_one("#input", ChatInput).load_text(text)
    await pilot.press("enter")


async def idle(app):
    async with asyncio.timeout(6):
        while app.state is not SessionState.IDLE:
            await asyncio.sleep(0.01)


def records(session):
    return [
        json.loads(row)
        for row in (session.session_dir / "conversation.jsonl")
        .read_text(encoding="utf8")
        .splitlines()
    ]


def test_cli_picker_filters_cancels_repairs_replays_and_appends(fixture_app):
    project, model, app = fixture_app

    async def check():
        target = await archived(project, "alpha 青禾", damaged=True, age=7 * 3600)
        await archived(project, "beta")
        await archived(project, "expired", age=31 * 86400)
        async with app.run_test(size=(90, 30)) as pilot:
            await command(app, pilot, "/memory")
            assert "暂无长期记忆" in visible(app) and not model.requests
            await command(app, pilot, "当前对话")
            await idle(app)
            original = app._runtime
            assert "项目指令青禾" in model.requests[-1].system.stable
            await command(app, pilot, "/resume")
            assert app.state.value == "resuming"
            options = app.query_one("#resume-options", OptionList)
            assert options.option_count == 3
            await pilot.press("down", "up")
            assert options.highlighted == 0
            await pilot.press("enter")
            await idle(app)
            assert app._runtime is original
            for key in ("escape", "ctrl+c"):
                await command(app, pilot, "/resume")
                await pilot.press("b")
                assert options.option_count == 1
                await pilot.press(key)
                assert app.state is SessionState.IDLE and app._runtime is original
            await command(app, pilot, "/resume")
            await pilot.press("a", "l", "p")
            assert options.option_count == 1
            label = str(options.get_option_at_index(0).prompt)
            assert "alpha" in label and "old-model" in label
            await pilot.press("enter")
            await idle(app)
            assert (
                app._session == target and app._runtime.scheduler.active is app._runtime
            )
            assert (
                "旧答复" in visible(app)
                and "当前对话" not in visible(app)
                and "6 小时" in visible(app)
            )
            assert [r["type"] for r in records(target)].count("resume_boundary") == 1
            await command(app, pilot, "续问")
            await idle(app)
            assert "6 小时" in model.requests[-1].reminder
            assert [m.content for m in model.requests[-1].messages] == [
                "alpha 青禾",
                "旧答复",
                "续问",
            ]
            await command(app, pilot, "/do")
            await idle(app)
            assert "6 小时" not in model.requests[-1].reminder
            assert [r["origin"] for r in records(target) if r.get("role") == "user"][
                -1
            ] == "command"
            assert app._runtime.success_count == 1
            assert load_session(target).messages == app.conv.messages()
            assert load_session(original.session).messages[-1].content == "答复完成"
            await command(app, pilot, "/exit")
        assert model.closed

    asyncio.run(check())


@pytest.mark.parametrize("action", ["cancel", "success", "fallback", "oversize"])
def test_resume_compacts_once_before_handoff(fixture_app, action):
    project, model, app = fixture_app

    async def check():
        target = await archived(project, "large", damaged=True, large=True)
        model.pause = "compact"
        if action in {"fallback", "oversize"}:
            model.summary = "invalid"
        if action == "oversize":
            # Extend a valid message before the incomplete tool call.
            path = target.session_dir / "conversation.jsonl"
            data = records(target)
            data[-2]["content"] += "x" * 115_000
            path.write_text(
                "".join(json.dumps(row) + "\n" for row in data), encoding="utf8"
            )
        async with app.run_test() as pilot:
            await command(app, pilot, "当前对话")
            await idle(app)
            previous = app._runtime
            await command(app, pilot, "/resume")
            await pilot.press("l", "enter")
            await asyncio.wait_for(model.entered.wait(), 5)
            assert app.state.value == "resuming" and app._runtime is previous
            assert SessionWriter.open(target, existing_only=True) is None
            await app.submit("/resume")
            await app.submit("正在恢复时的新输入")
            if action == "cancel":
                await pilot.press("escape")
            else:
                model.release.set()
            await idle(app)
            assert len([r for r in model.requests if r.purpose == "compact"]) == 1
            snapshots = [
                r
                for r in records(target)
                if r["type"] in {"compact", "resume_boundary"}
            ]
            if action in {"cancel", "oversize"}:
                assert (
                    app._runtime is previous
                    and "当前对话" in visible(app)
                    and not snapshots
                )
                writer = SessionWriter.open(target, existing_only=True)
                assert writer is not None
                await writer.aclose()
            else:
                assert app._session == target
                assert [r["type"] for r in snapshots] == [
                    "compact" if action == "success" else "resume_boundary"
                ]
                assert snapshots[0]["discard_range"]
                assert load_session(target).messages == app.conv.messages()
            await command(app, pilot, "/exit")

    asyncio.run(check())


@pytest.mark.parametrize("approval", [False, True])
def test_busy_resume_preserves_foreground_and_quit_settles(fixture_app, approval):
    project, model, app = fixture_app

    async def check():
        async with app.run_test() as pilot:
            model.pause = None if approval else "chat"
            await command(app, pilot, "write" if approval else "等待")
            async with asyncio.timeout(3):
                while not (app._approval if approval else model.entered.is_set()):
                    await asyncio.sleep(0.01)
            pending = app._approval
            composer = app.query_one("#input", ChatInput)
            composer.focus()
            await command(app, pilot, "/resume")
            assert not composer.text
            if approval:
                assert app.focused is app.query_one("#approval-options")
            assert (
                "恢复" in visible(app)
                and app.state is SessionState.STREAMING
                and app._approval is pending
            )
            await app.action_quit()
        assert model.closed and not (project / "note.txt").exists()
        rows = records(app._session)
        if approval:
            assert any(r.get("tool_results") for r in rows)
        assert any(
            r.get("outcome") == "cancelled" or r["type"] == "rollback" for r in rows
        )
        writer = SessionWriter.open(app._session, existing_only=True)
        assert writer
        await writer.aclose()

    asyncio.run(check())


def test_exit_drains_explicit_memory_before_closing(fixture_app):
    _, model, app = fixture_app

    async def check():
        model.pause = "extract"
        async with app.run_test() as pilot:
            await command(app, pilot, "记住青禾")
            await asyncio.wait_for(model.entered.wait(), 3)
            stop = asyncio.create_task(app.action_quit())
            await asyncio.sleep(0.05)
            assert not model.closed and "保存" in visible(app)
            model.release.set()
            await stop
        assert model.closed and any(
            r["type"] == "memory_processed" for r in records(app._session)
        )

    asyncio.run(check())


def test_empty_exit_never_lists_archive(fixture_app):
    project, model, app = fixture_app

    async def check():
        async with app.run_test() as pilot:
            await command(app, pilot, "/resume")
            assert "暂无" in visible(app)
            await command(app, pilot, "/exit")
        assert not list_sessions(project) and model.closed

    asyncio.run(check())


def test_exit_after_archive_close_error_reports_and_releases_resources(
    fixture_app, monkeypatch, capsys
):
    project, model, app = fixture_app

    async def check():
        with patch.object(model, "aclose", wraps=model.aclose) as close:
            async with app.run_test() as pilot:
                await command(app, pilot, "已归档的问答")
                await idle(app)
                writer = app._runtime.writer
                release = writer._release

                def fail_after_release():
                    release()
                    raise OSError("private-fixture-key")

                monkeypatch.setattr(writer, "_release", fail_after_release)
                await command(app, pilot, "/exit")
            close.assert_awaited_once()
        assert model.closed and app._cleanup_task.done()
        assert [item.title for item in list_sessions(project)] == ["已归档的问答"]
        writer = SessionWriter.open(app._session, existing_only=True)
        assert writer is not None
        await writer.aclose()

    asyncio.run(check())
    output = capsys.readouterr().err
    assert "存档" in output and "关闭" in output and "private-fixture-key" not in output


def test_exit_after_explicit_extraction_timeout_closes_provider_once(fixture_app):
    _, model, app = fixture_app

    async def check():
        model.pause = "extract"
        async with asyncio.timeout(15):
            with patch.object(model, "aclose", wraps=model.aclose) as close:
                async with app.run_test() as pilot:
                    await command(app, pilot, "remember this")
                    await asyncio.wait_for(model.entered.wait(), 2)
                    await command(app, pilot, "/exit")
                close.assert_awaited_once()
        assert model.closed and not load_session(app._session).processed_turn_ids
        writer = SessionWriter.open(app._session, existing_only=True)
        assert writer
        await writer.aclose()

    asyncio.run(check())


def test_resume_keeps_committed_ui_when_previous_writer_close_fails(
    fixture_app, monkeypatch
):
    project, model, app = fixture_app

    async def check():
        target = await archived(project, "target", damaged=True)
        async with app.run_test() as pilot:
            await command(app, pilot, "原会话")
            await idle(app)
            previous = app._runtime.writer
            release = previous._release

            def closing_error():
                release()
                raise OSError("fixture")

            monkeypatch.setattr(previous, "_release", closing_error)
            await command(app, pilot, "/resume")
            await pilot.press("t", "enter")
            await idle(app)
            screen = visible(app)
            assert app._session == target and app._scheduler.active == app._runtime
            assert "已恢复会话" in screen and "旧答复" in screen and "已修复" in screen
            assert "原会话" in screen and "关闭" in screen and "无法恢复" not in screen
            await command(app, pilot, "继续")
            await idle(app)
            assert model.requests[-1].messages[0].content == "target"
            assert load_session(target).messages[-2].content == "继续"
            await command(app, pilot, "/exit")

    asyncio.run(check())


def _contending_terminal(project, home, first, other, ready):
    os.chdir(project)
    model = Model()
    config = ProviderConfig("fixture", "openai", "placeholder", "fixture")

    async def check():
        app = cli._app([config], project, None, new_default_registry(project))
        async with app.run_test() as pilot:
            await command(app, pilot, first)
            await idle(app)
            session = app._session
            assert app._runtime.writer and load_session(session).title == first, (
                visible(app)
            )
            await asyncio.to_thread(ready.wait)
            await command(app, pilot, "/resume")
            async with asyncio.timeout(3):
                while app.query_one("#resume-options", OptionList).option_count != 2:
                    await asyncio.sleep(0.01)
            await pilot.press(*other, "enter")
            await idle(app)
            assert "占用" in visible(app) and app._session == session, visible(app)
            await command(app, pilot, "继续")
            await idle(app)
            assert load_session(session).messages[-2].content == "继续"
            await asyncio.to_thread(ready.wait)
            await command(app, pilot, "/exit")
        assert model.closed

    with (
        patch.object(Path, "home", return_value=home),
        patch.object(select, "new_provider", return_value=model),
    ):
        try:
            asyncio.run(check())
        except BaseException:
            ready.abort()
            raise


def test_two_processes_keep_their_writers_on_opposing_resume(tmp_path):
    project, home = tmp_path / "project", tmp_path / "home"
    (project / ".zhisway").mkdir(parents=True)
    home.mkdir()
    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Barrier(2, timeout=15)
    processes = [
        ctx.Process(
            target=_contending_terminal, args=(project, home, first, other, ready)
        )
        for first, other in (("alpha", "beta"), ("beta", "alpha"))
    ]
    for process in processes:
        process.start()
    try:
        for process in processes:
            process.join(26)
        assert [p.exitcode for p in processes] == [0, 0]
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(3)


@pytest.mark.skipif(os.name != "nt", reason="Windows extended path resolution")
def test_windows_first_directory_creation_rechecks_transient_extended_path(
    tmp_path, monkeypatch
):
    resolve = Path.resolve
    prefixed = False

    def concurrent_directory_creation(path, *args, **kwargs):
        nonlocal prefixed
        value = resolve(path, *args, **kwargs)
        if path.parent.name == "sessions" and not prefixed:
            prefixed = True
            return Path("\\\\?\\" + str(value))
        return value

    monkeypatch.setattr(Path, "resolve", concurrent_directory_creation)
    session = SessionContext.create(tmp_path)
    assert prefixed and session.session_dir.is_dir()
    writer = SessionWriter.open(session)
    assert writer is not None
    asyncio.run(writer.aclose())


@pytest.mark.parametrize("failure", ["boundary", "open"])
def test_unwritable_archive_preserves_chat(fixture_app, monkeypatch, failure):
    project, _, app = fixture_app

    async def check():
        target = await archived(project, "target", damaged=True)
        if failure == "open":
            monkeypatch.setattr(
                SessionWriter, "open", classmethod(lambda *args, **kwargs: blocked())
            )
        async with app.run_test() as pilot:

            def fail_boundary(writer, record):
                if record.kind == "resume_boundary":
                    blocked()
                return write(writer, record)

            write = SessionWriter._write
            monkeypatch.setattr(SessionWriter, "_write", fail_boundary)
            await command(app, pilot, "我的原会话")
            await idle(app)
            if failure == "open":
                assert "存档不可用" in visible(app)
            original = app._runtime
            await command(app, pilot, "/resume")
            await pilot.press("t", "enter")
            await idle(app)
            assert app._runtime is original and "无法恢复" in visible(app)
            assert "我的原会话" in visible(app) and len(records(target)) == 3
            await command(app, pilot, "还能继续")
            await idle(app)
            assert app.conv.messages()[-2].content == "还能继续"
            await command(app, pilot, "/exit")

    def blocked():
        raise PermissionError("fixture")

    asyncio.run(check())


def test_textual_shutdown_settles_active_approval_before_provider_close(fixture_app):
    _, model, app = fixture_app

    async def check():
        async with app.run_test() as pilot:
            await command(app, pilot, "write")
            async with asyncio.timeout(3):
                while app._approval is None:
                    await asyncio.sleep(0.01)
            task = app._stream_task
            session = app._session
        assert task.done() and task.exception() is None and model.closed
        assert records(session)[-1]["outcome"] == "cancelled"

    asyncio.run(check())


def test_picker_scan_owns_state_and_cannot_reopen_after_escape(
    fixture_app, monkeypatch
):
    project, model, app = fixture_app
    started = [Event(), Event()]
    release = [Event(), Event()]
    finished = [Event(), Event()]
    scans = iter(range(2))

    def scan(directory):
        number = next(scans)
        started[number].set()
        assert release[number].wait(5)
        sessions = list_sessions(directory)
        finished[number].set()
        return sessions

    monkeypatch.setattr(tui_app, "list_sessions", scan)

    async def check():
        await archived(project, "target")
        async with app.run_test() as pilot:
            try:
                await command(app, pilot, "/resume")
                assert await asyncio.to_thread(started[0].wait, 2)
                assert app.state.value == "resuming"
                await app.submit("列表期间的输入")
                await asyncio.wait_for(pilot.press("escape"), 1)
                assert app.state is SessionState.IDLE and not model.requests
                assert "已取消恢复" in visible(app)
                await command(app, pilot, "取消扫描后立刻提问")
                await idle(app)
                assert model.requests[-1].messages[-1].content == "取消扫描后立刻提问"
                await command(app, pilot, "/resume")
                assert await asyncio.to_thread(started[1].wait, 2)
                release[0].set()
                assert await asyncio.to_thread(finished[0].wait, 2)
                await pilot.pause()
                assert app.state.value == "resuming"
                assert not app.query_one("#resume-options").is_on_screen
                await pilot.press("escape")
                assert app.state is SessionState.IDLE
            finally:
                for gate in release:
                    gate.set()
            assert await asyncio.to_thread(finished[1].wait, 2)
            await pilot.pause()
            assert (
                app.state is SessionState.IDLE
                and not app.query_one("#resume-options").is_on_screen
            )
            await command(app, pilot, "/exit")

    asyncio.run(check())


def test_memory_command_shows_both_scopes_before_first_request(fixture_app):
    project, model, app = fixture_app
    for root, name in ((project, "项目记录"), (Path.home(), "用户记录")):
        notes = root / ".zhisway" / "memory"
        notes.mkdir(parents=True, exist_ok=True)
        (notes / "MEMORY.md").write_text(name, encoding="utf8")

    async def check():
        async with app.run_test() as pilot:
            await command(app, pilot, "/memory")
            assert "项目记录" in visible(app) and "用户记录" in visible(app)
            assert not model.requests
            await command(app, pilot, "/exit")

    asyncio.run(check())


def test_both_archives_remain_locked_until_repair_write_finishes(
    fixture_app, monkeypatch
):
    project, _, app = fixture_app
    writing, release = Event(), Event()
    write = SessionWriter._write

    def gated(writer, record):
        if record.kind == "resume_boundary":
            writing.set()
            assert release.wait(3)
        write(writer, record)

    async def check():
        target = await archived(project, "target", damaged=True)
        monkeypatch.setattr(SessionWriter, "_write", gated)
        async with app.run_test() as pilot:
            await command(app, pilot, "原会话")
            await idle(app)
            original = app._runtime
            await command(app, pilot, "/resume")
            await pilot.press("t", "enter")
            try:
                assert await asyncio.to_thread(writing.wait, 2)
                assert app._runtime is app._scheduler.active is original
                for session in (target, original.session):
                    assert SessionWriter.open(session, existing_only=True) is None
            finally:
                release.set()
            await idle(app)
            assert (
                app._session == target
                and records(target)[-1]["type"] == "resume_boundary"
            )
            released = SessionWriter.open(original.session, existing_only=True)
            assert released is not None
            await released.aclose()
            await command(app, pilot, "/exit")

    asyncio.run(check())


def test_quit_drains_in_flight_foreground_write(fixture_app, monkeypatch):
    _, model, app = fixture_app
    writing, release = Event(), Event()
    write = SessionWriter._write

    def gated(writer, record):
        if record.message and record.message.role == "user":
            writing.set()
            assert release.wait(3)
        write(writer, record)

    monkeypatch.setattr(SessionWriter, "_write", gated)

    async def check():
        async with app.run_test() as pilot:
            await command(app, pilot, "写入中的回合")
            assert await asyncio.to_thread(writing.wait, 2)
            quit_task = asyncio.create_task(app.action_quit())
            try:
                await asyncio.sleep(0.05)
                assert not quit_task.done() and not model.closed and not model.requests
            finally:
                release.set()
            await quit_task
        assert model.closed and records(app._session)[-1]["outcome"] == "cancelled"
        released = SessionWriter.open(app._session, existing_only=True)
        assert released is not None
        await released.aclose()

    asyncio.run(check())
