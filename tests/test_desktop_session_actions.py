import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import time

import pytest

pytest.importorskip("fastapi")

from desktop_support import (
    ScriptedModel,
    configure,
    new_session,
    poll,
    register,
    submit,
)
from fastapi.testclient import TestClient

from zhisway.compact.state import SessionContext
from zhisway.desktop_api.app import create_app
from zhisway.desktop_api.service import DesktopService
from zhisway.session import SessionWriter, cleanup_sessions
from zhisway.session import manage as session_manage


@pytest.fixture(autouse=True)
def model(monkeypatch):
    provider = ScriptedModel()
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda *_a, **_kw: provider
    )


def client():
    return TestClient(create_app("host"), headers={"Authorization": "Bearer host"})


def test_rename_and_reversible_archive_survive_restart_without_changing_history(
    tmp_path,
):
    configure(tmp_path)
    with client() as http:
        sessions = register(http, tmp_path)
        session = new_session(http, sessions)
        sid = session.rsplit("/", 1)[1]
        run = submit(http, session, "First prompt")
        assert poll(http, run, lambda snap: snap["status"] == "finished")["saved"]
        archive = SessionContext.open(tmp_path, sid).session_dir / "conversation.jsonl"
        original = archive.read_bytes()

        renamed = http.patch(session, json={"title": "  中文改名  "})
        assert renamed.status_code == 200
        assert renamed.json()["title"] == "中文改名"
        assert renamed.json() == http.get(sessions).json()[0]
        assert http.patch(session, json={"archived": True}).json()["archived"]
        assert http.get(sessions).json() == []
        assert http.get(sessions + "?archived=true").json()[0]["session_id"] == sid
        assert archive.read_bytes() == original

    with client() as http:
        sessions = register(http, tmp_path)
        session = sessions + "/" + sid
        detail = http.get(session).json()
        assert detail["title"] == "中文改名" and detail["archived"]
        assert detail["history"][0]["content"] == "First prompt"
        blocked = http.post(
            session + "/runs",
            json={"text": "Archived send", "model_id": 0, "request_id": "archived"},
        )
        assert blocked.status_code == 409 and blocked.json()["code"] == "archived"
        restored = http.patch(session, json={"archived": False})
        assert (
            restored.json()["title"] == "中文改名" and not restored.json()["archived"]
        )
        assert http.get(sessions + "?archived=true").json() == []
        assert http.get(sessions).json() == [restored.json()]
        assert archive.read_bytes() == original
        run = submit(http, session, "Continue after restore", "continue")
        assert poll(http, run, lambda snap: snap["status"] == "finished")["saved"]


def test_delete_blocks_pending_unsaved_run_then_removes_archive_and_cached_run(
    tmp_path, monkeypatch
):
    configure(tmp_path)
    release = Event()
    activate = DesktopService.activate

    async def wait_before_saving(service, *args):
        await asyncio.to_thread(release.wait, 5)
        return await activate(service, *args)

    monkeypatch.setattr(DesktopService, "activate", wait_before_saving)
    with client() as http:
        sessions = register(http, tmp_path)
        session = new_session(http, sessions)
        sid = session.rsplit("/", 1)[1]
        run = submit(http, session, "edit fixture")
        try:
            assert not http.get(run).json()["saved"]
            assert http.delete(session).status_code == 409
        finally:
            release.set()
        snap = poll(http, run, lambda value: value["pending"])
        assert http.patch(session, json={"archived": True}).status_code == 409
        rename = http.patch(session, json={"title": "Pending approval"})
        assert (
            rename.status_code == 200 and rename.json()["title"] == "Pending approval"
        )
        approval = run + "/approvals/" + snap["pending"][0]["id"]
        assert http.post(approval, json={"decision": "deny"}).status_code == 200
        assert poll(http, run, lambda snap: snap["status"] == "finished")["saved"]

        assert http.delete(session).json() == {"removed": True}
        assert not (tmp_path / ".zhisway" / "sessions" / sid).exists()
        assert http.get(session).status_code == 404
        assert http.get(run).status_code == 404
        assert http.delete(session).status_code == 404
        assert http.get(sessions).json() == []
        assert (
            http.post(
                session + "/runs",
                json={"text": "edit fixture", "model_id": 0, "request_id": "key"},
            ).status_code
            == 404
        )
        draft = new_session(http, sessions, "unused")
        assert http.delete(draft).json() == {"removed": True}
        assert http.get(draft).status_code == 404


def test_session_changes_validate_ownership_ids_content_and_external_delete_lock(
    tmp_path,
):
    configure(tmp_path)
    another = tmp_path / "other"
    another.mkdir()
    with client() as http:
        sessions = register(http, tmp_path)
        session = new_session(http, sessions)
        sid = session.rsplit("/", 1)[1]
        run = submit(http, session, "Original")
        assert poll(http, run, lambda snap: snap["status"] == "finished")["saved"]
        for body in [
            {},
            {"title": "blank\nline"},
            {"title": "   "},
            {"title": "a" * 121},
            {"title": 1},
            {"title": "valid", "archived": False},
            {"archived": "true"},
            {"archived": True, "extra": True},
        ]:
            assert http.patch(session, json=body).status_code == 422
        foreign = register(http, another) + "/" + sid
        malformed = sessions + "/invalid-id"
        for path in (foreign, malformed):
            assert http.patch(path, json={"title": "invalid"}).status_code == 404
            assert http.delete(path).status_code == 404
        assert http.get(session).json()["title"] == "Original"

    writer = SessionWriter.open(SessionContext.open(tmp_path, sid), existing_only=True)
    assert writer is not None
    try:
        with client() as http:
            session = register(http, tmp_path) + "/" + sid
            assert http.delete(session).status_code == 409
            assert http.get(session).json()["history"][0]["content"] == "Original"
    finally:
        asyncio.run(writer.aclose())


def test_archive_and_delete_refuse_to_discard_current_unsaved_messages(
    tmp_path, monkeypatch
):
    configure(tmp_path)
    with client() as http:
        sessions = register(http, tmp_path)
        session = new_session(http, sessions)
        run = submit(http, session, "Saved history")
        assert poll(http, run, lambda snap: snap["status"] == "finished")["saved"]

        async def fail_archive(*_args):
            raise OSError("simulated disk error")

        monkeypatch.setattr(SessionWriter, "append_async", fail_archive)
        run = submit(http, session, "Unsaved addition", "next")
        assert not poll(http, run, lambda snap: snap["status"] == "finished")["saved"]
        runtime = http.get("/v1/runtime").json()
        assert runtime["unsaved"]
        assert runtime["unsaved_workspace_id"] == sessions.split("/")[-2]
        blocked = http.patch(session, json={"archived": True})
        assert blocked.status_code == 409 and blocked.json()["code"] == "unsaved"
        blocked = http.delete(session)
        assert blocked.status_code == 409 and blocked.json()["code"] == "unsaved"
        assert http.get(sessions + "?archived=true").json() == []
        assert http.get(sessions).json()[0]["title"] == "Saved history"


def test_archived_sessions_survive_ordinary_retention_cleanup(tmp_path):
    configure(tmp_path)
    with client() as http:
        sessions = register(http, tmp_path)
        saved = new_session(http, sessions, "saved")
        ordinary = new_session(http, sessions, "ordinary")
        for session in (saved, ordinary):
            run = submit(http, session, "Conversation history")
            assert poll(http, run, lambda snap: snap["status"] == "finished")["saved"]
        saved_id = http.patch(saved, json={"archived": True}).json()["session_id"]

    assert cleanup_sessions(tmp_path, now=int(time()) + 31 * 86400) == 1
    with client() as http:
        sessions = register(http, tmp_path)
        assert http.get(sessions).json() == []
        archived = http.get(sessions + "?archived=true").json()
        assert [row["session_id"] for row in archived] == [saved_id]
        assert (
            http.get(sessions + "/" + saved_id).json()["history"][0]["content"]
            == "Conversation history"
        )


def test_concurrent_delete_is_blocked_until_first_delete_finishes(
    tmp_path, monkeypatch
):
    configure(tmp_path)
    removing, release = Event(), Event()
    from zhisway.desktop_api import service

    remove = service.remove_session

    def hold_removal(*args, **kwargs):
        removing.set()
        assert release.wait(5)
        return remove(*args, **kwargs)

    monkeypatch.setattr(service, "remove_session", hold_removal)
    with client() as http, ThreadPoolExecutor(max_workers=1) as executor:
        session = new_session(http, register(http, tmp_path))
        first = executor.submit(http.delete, session)
        try:
            assert removing.wait(5)
            assert http.delete(session).status_code == 409
        finally:
            release.set()
        assert first.result(timeout=5).json() == {"removed": True}
        assert http.delete(session).status_code == 404


def test_desktop_recovers_deferred_delete_on_next_workspace_open(tmp_path, monkeypatch):
    configure(tmp_path)
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        sid = session.rsplit("/", 1)[1]
        run = submit(http, session, "Persist before removal")
        assert poll(http, run, lambda snap: snap["status"] == "finished")["saved"]

        def fail_remove(*_args):
            raise PermissionError("simulated lock on tombstone contents")

        with monkeypatch.context() as patches:
            patches.setattr(session_manage.shutil, "rmtree", fail_remove)
            assert http.delete(session).json() == {"removed": True}
        tombstone = tmp_path / ".zhisway" / "sessions" / ".deleting" / sid
        assert tombstone.is_dir()

    with client() as http:
        sessions = register(http, tmp_path)
        assert not tombstone.exists()
        assert http.get(sessions + "/" + sid).status_code == 404
