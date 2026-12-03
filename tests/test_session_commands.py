import asyncio

import pytest
from test_commands_tui import displayed, make_app

from zhisway.compact.state import SessionContext
from zhisway.llm import Message, StreamEvent, Usage
from zhisway.session import Record, SessionWriter, list_sessions, load_session


def test_clear_resets_usage_and_resume_by_id_restores_it(tmp_path, monkeypatch):
    app, provider, original = make_app(tmp_path, monkeypatch)

    async def with_usage(request):
        provider.requests.append(request)
        yield StreamEvent(text="收到")
        yield StreamEvent(usage=Usage(11, 6))
        yield StreamEvent(done=True)

    monkeypatch.setattr(provider, "stream", with_usage)

    async def scenario():
        async with app.run_test(size=(88, 27)):
            await app.submit("原始问题")
            await asyncio.wait_for(app._stream_task, 3)
            assert app._usage == Usage(11, 6)
            await app.submit("/clear")
            assert app._session != original
            assert app._usage == Usage() and not app.conv.messages()
            assert list_sessions(tmp_path)[0].session_id == original.session_id
            await app.submit(f"/session resume {original.session_id}")
            await asyncio.wait_for(app._resume_task, 3)
            assert app._session == original and app._usage == Usage(11, 6)
            assert app.conv.messages()[0] == Message("user", "原始问题")
            await app.submit(f"/session delete {original.session_id}")
            assert "当前会话" in displayed(app)
            assert original.session_dir.exists()

    asyncio.run(scenario())


def test_delete_rejects_locked_then_resumes_cleanup(tmp_path, monkeypatch):
    from zhisway.session import manage

    original = SessionContext.create(tmp_path)
    writer = SessionWriter.open(original)
    writer.append(Record("message", message=Message("user", "删除目标")))
    with pytest.raises(manage.SessionBusy):
        manage.remove_session(original)
    asyncio.run(writer.aclose())

    calls = []
    original_remove = manage.shutil.rmtree

    def interrupt(path):
        calls.append(path)
        raise OSError("模拟清理中断")

    monkeypatch.setattr(manage.shutil, "rmtree", interrupt)
    assert not manage.remove_session(original)
    assert len(calls) == 1 and calls[0].name == original.session_id
    assert list_sessions(tmp_path) == []
    assert calls[0].exists()

    monkeypatch.setattr(manage.shutil, "rmtree", original_remove)
    assert manage.remove_session(original)
    assert not original.session_dir.exists()


def test_legacy_archive_has_no_invented_usage(tmp_path):
    session = SessionContext.create(tmp_path)
    writer = SessionWriter.open(session)
    writer.append(Record("message", message=Message("user", "旧存档")))
    asyncio.run(writer.aclose())
    loaded = load_session(session)
    assert loaded.title == "旧存档"
    assert loaded.usage == Usage()
    assert loaded.usage_incomplete
