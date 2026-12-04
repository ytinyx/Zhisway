import pytest

from zhisway.compact.state import SessionContext
from zhisway.permission.engine import new_engine
from zhisway.session import load_session

pytest.importorskip("fastapi")

from desktop_support import configure, new_session, register, submit
from test_desktop_lifecycle import client, model  # noqa: F401
from test_desktop_review import command, decide, finished, pending, stub


def make_change(http, session):
    run = submit(http, session, "edit fixture")
    approval = pending(http, run)["pending"][0]
    assert http.get(session + "/checkpoints").status_code == 409
    assert decide(http, run, approval, "allow").status_code == 200
    assert finished(http, run)["outcome"] == "success"
    return run


def checkpoint(http, session):
    response = http.get(session + "/checkpoints")
    response.raise_for_status()
    (item,) = response.json()
    assert item["label"] == "edit fixture"
    assert set(item) == {"id", "label", "timestamp"}
    return item["id"]


@pytest.mark.parametrize("restart", [False, True])
def test_rewind_uses_the_saved_checkpoint_and_keeps_chat(tmp_path, model, restart):  # noqa: F811
    configure(tmp_path)
    path = tmp_path / "created.txt"
    if restart:
        with client() as http:
            session = new_session(http, register(http, tmp_path))
            make_change(http, session)
        sid = session.rsplit("/", 1)[1]
        (tmp_path / ".zhisway" / "config.yaml").unlink()

    with client() as http:
        sessions = register(http, tmp_path)
        if restart:
            session = sessions + "/" + sid
            run = None
        else:
            session = new_session(http, sessions)
            run = make_change(http, session)
            sid = session.rsplit("/", 1)[1]
        context = SessionContext.open(tmp_path, sid)
        before = load_session(context)
        selected = checkpoint(http, session)
        preview = http.post(
            session + "/file-rewind/preview", json={"checkpoint_id": selected}
        )
        preview.raise_for_status()
        assert preview.json()["changes"] == [
            {"path": "created.txt", "action": "remove"}
        ]
        assert path.read_text(encoding="utf8") == "fixture output"
        body = {"preview_id": preview.json()["preview_id"]}
        wrong_mode = http.post(
            session + "/file-rewind", json={**body, "mode": "acceptEdits"}
        )
        assert wrong_mode.status_code == 409
        applied = http.post(session + "/file-rewind", json=body)
        applied.raise_for_status()
        assert applied.json() == {"checkpoint_id": selected, "paths": ["created.txt"]}
        assert not path.exists()
        after = load_session(context)
        assert after.messages == before.messages
        assert len(after.committed_rewinds - before.committed_rewinds) == 1
        assert http.post(session + "/file-rewind", json=body).status_code == 409
        if run:
            assert http.get(run).json()["changes"] == []


def test_rewind_refuses_external_edits_and_plan_mode(tmp_path, model):  # noqa: F811
    configure(tmp_path)
    path = tmp_path / "created.txt"
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        assert http.get(session + "/checkpoints").status_code == 409
        make_change(http, session)
        body = {"checkpoint_id": checkpoint(http, session)}
        url = session + "/file-rewind/preview"
        assert http.post(url, json={**body, "mode": "plan"}).status_code == 403
        preview = http.post(url, json=body)
        preview.raise_for_status()
        path.write_text("user change", encoding="utf8")
        rejected = http.post(
            session + "/file-rewind", json={"preview_id": preview.json()["preview_id"]}
        )
        assert rejected.status_code == 409
        assert "外部" in rejected.text
        assert str(tmp_path) not in rejected.text
        assert path.read_text(encoding="utf8") == "user change"


def test_rewind_restores_bytes_and_rechecks_terminal_permissions(tmp_path, monkeypatch):
    configure(tmp_path)
    path = tmp_path / "created.txt"
    original = b"first\r\nsecond\r\n"
    path.write_bytes(original)
    stub(
        monkeypatch,
        [
            command("read_file", "r", path=path.name),
            command("write_file", "w", path=path.name, content="fixture output"),
        ],
    )
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        make_change(http, session)
        body = {"checkpoint_id": checkpoint(http, session), "mode": "acceptEdits"}
        url = session + "/file-rewind/preview"
        preview = http.post(url, json=body)
        preview.raise_for_status()
        assert preview.json()["changes"] == [
            {"path": "created.txt", "action": "restore"}
        ]
        token = {"preview_id": preview.json()["preview_id"], "mode": "acceptEdits"}
        engine = new_engine(tmp_path)
        engine.change_local_rules(engine.local_settings(), "ask", "Edit(created.txt)")
        assert http.post(session + "/file-rewind", json=token).status_code == 409
        engine.change_local_rules(engine.local_settings(), "deny", "Edit(created.txt)")
        assert http.post(url, json=body).status_code == 403
        assert path.read_bytes() == b"fixture output"

        body["mode"] = "default"
        settings = tmp_path / ".zhisway" / "settings.local.yaml"
        settings.unlink()
        preview = http.post(url, json=body)
        preview.raise_for_status()
        token = {"preview_id": preview.json()["preview_id"]}
        applied = http.post(session + "/file-rewind", json=token)
        applied.raise_for_status()
        assert path.read_bytes() == original
