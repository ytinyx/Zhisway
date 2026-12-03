import asyncio
import json

import pytest
from test_commands_tui import displayed, make_app
from test_rewind_tui import record_two_rounds

from zhisway.compact.state import SessionContext
from zhisway.llm import Message, StreamEvent
from zhisway.memory import MemoryManager
from zhisway.permission.engine import new_engine
from zhisway.session import Record, SessionWriter, list_sessions, load_session
from zhisway.session.manage import SessionBusy, remove_session
from zhisway.session.rewind import rewind_record
from zhisway.tool import file_history, new_default_registry


def test_retry_rehydrates_live_conversation_after_durable_commit(tmp_path, monkeypatch):
    app, provider, session = make_app(
        tmp_path, monkeypatch, registry=new_default_registry(tmp_path)
    )

    async def scenario():
        async with app.run_test(size=(90, 30)) as pilot:
            await record_two_rounds(app, provider)
            point = load_session(session).checkpoints[-1]
            await app.submit(f"/rewind {point.identifier} both")
            await pilot.pause()
            original = file_history._json

            def fail_after_commit(path, value):
                if path.name == "files.json":
                    raise OSError("temporary settlement failure")
                original(path, value)

            with monkeypatch.context() as patch:
                patch.setattr(file_history, "_json", fail_after_commit)
                await pilot.click("#confirm-apply")
                for _ in range(20):
                    if "回退未能完成" in displayed(app):
                        break
                    await pilot.pause(0.05)
            assert load_session(session).committed_rewinds
            await app.submit("/rewind retry")
            assert [m.content for m in app.conv.messages() if m.role == "user"] == [
                "第一轮项目修改"
            ]

    asyncio.run(scenario())


def test_pending_owner_cannot_be_deleted_before_recovery(tmp_path):
    session = SessionContext.create(tmp_path)
    writer = SessionWriter.open(session)
    writer.append(Record("message", Message("user", "保存目标")))
    asyncio.run(writer.aclose())
    history = file_history.FileHistory(session)
    history.pointer.write_text(session.session_id, encoding="ascii")
    with pytest.raises(SessionBusy):
        remove_session(session)
    writer = SessionWriter.open(session)
    history.settle()
    asyncio.run(writer.aclose())
    assert remove_session(session)


def test_review_only_archive_can_resume_without_counting_as_user(tmp_path, monkeypatch):
    app, _, session = make_app(tmp_path, monkeypatch)

    async def scenario():
        async with app.run_test(size=(90, 30)):
            await app.submit("/review 咨询")
            await asyncio.wait_for(app._stream_task, 3)
            assert [item.session_id for item in list_sessions(tmp_path)] == [
                session.session_id
            ]
            assert not load_session(session).successful_turns
            await app.submit("/clear")
            await app.submit(f"/session resume {session.session_id}")
            await asyncio.wait_for(app._resume_task, 3)
            assert app._session == session and len(app.conv.messages()) == 2

    asyncio.run(scenario())


def test_rewind_refuses_after_in_memory_archive_failure(tmp_path, monkeypatch):
    app, _, session = make_app(tmp_path, monkeypatch)

    async def scenario():
        async with app.run_test(size=(90, 30)) as pilot:
            await app.submit("写入一轮")
            await asyncio.wait_for(app._stream_task, 3)
            app._runtime._archive_failed = True
            point = load_session(session).checkpoints[-1]
            await app.submit(f"/rewind {point.identifier} conversation")
            await pilot.pause()
            assert "存档中断" in displayed(app)

    asyncio.run(scenario())


def test_detached_extraction_cannot_recreate_rewound_notes(tmp_path, monkeypatch):
    memory = MemoryManager(tmp_path, user_home=tmp_path / "home")
    app, provider, session = make_app(tmp_path, monkeypatch, memory=memory)

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()

        async def stream(request):
            if request.purpose == "extract":
                entered.set()
                await release.wait()
                value = [
                    {
                        "op": "create",
                        "scope": "project",
                        "type": "project_knowledge",
                        "slug": "stale",
                        "title": "旧任务",
                        "description": "过期结果",
                        "body": "删除回合",
                    }
                ]
                yield StreamEvent(text=json.dumps(value, ensure_ascii=False))
            else:
                yield StreamEvent(text="已记录")
            yield StreamEvent(done=True, finish_reason="stop")

        provider.stream = stream
        async with app.run_test(size=(90, 30)):
            try:
                await app.submit("请记住过期的发布流程")
                await asyncio.wait_for(app._stream_task, 3)
                await asyncio.wait_for(entered.wait(), 3)
                await app.submit("/clear")
                old = SessionWriter.open(session, existing_only=True)
                assert old is not None
                point = load_session(session).checkpoints[-1]
                await old.append_async(rewind_record(point.identifier, "conversation"))
                await old.aclose()
                release.set()
                await asyncio.wait_for(app._scheduler.drain(), 3)
                assert memory.note_count() == 0
            finally:
                release.set()

    asyncio.run(scenario())


def test_different_terminal_can_deny_a_rewind_after_preview(tmp_path, monkeypatch):
    engine = new_engine(tmp_path, user_home=tmp_path / "home")
    app, provider, session = make_app(
        tmp_path,
        monkeypatch,
        registry=new_default_registry(tmp_path),
        permission_engine=engine,
    )

    async def scenario():
        async with app.run_test(size=(90, 30)) as pilot:
            await record_two_rounds(app, provider)
            point = load_session(session).checkpoints[-1]
            await app.submit(f"/rewind {point.identifier} both")
            await pilot.pause()
            other = new_engine(tmp_path, user_home=tmp_path / "home")
            other.change_local_rules(
                other.local_settings(), "deny", "Write(second.txt)"
            )
            await pilot.click("#confirm-apply")
            for _ in range(20):
                if "拒绝规则" in displayed(app):
                    break
                await pilot.pause(0.05)
            assert "拒绝规则" in displayed(app)
            assert (tmp_path / "second.txt").exists()
            assert not load_session(session).committed_rewinds

    asyncio.run(scenario())


def test_degraded_archive_still_respects_workspace_file_conflict(tmp_path):
    class Interrupted(BaseException):
        pass

    def interrupt():
        raise Interrupted

    owner = SessionContext.create(tmp_path)
    writer = SessionWriter.open(owner)
    original = file_history.FileHistory(owner)
    target = tmp_path / "bytes.txt"
    target.write_bytes(b"before")
    original.track_write(target, b"after", lambda: target.write_bytes(b"after"))
    with pytest.raises(Interrupted):
        original.rewind(original.preview(""), "1" * 32, interrupt)
    asyncio.run(writer.aclose())
    target.write_bytes(b"changed elsewhere")
    faulted = file_history.FileHistory(
        SessionContext.create(tmp_path), tracked=False, writer_owned=False
    )
    with pytest.raises(file_history.HistoryError, match="备份"):
        faulted.track_write(target, b"replace", lambda: target.write_bytes(b"replace"))
    assert target.read_bytes() == b"changed elsewhere"
