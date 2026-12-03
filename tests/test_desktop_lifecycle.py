import asyncio
from pathlib import Path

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
from test_worktree_manager import repo  # noqa: F401

from zhisway.compact.state import SessionContext
from zhisway.desktop_api.app import create_app
from zhisway.session import SessionWriter
from zhisway.worktree.manager import Manager


@pytest.fixture
def model(monkeypatch):
    provider = ScriptedModel()
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda *_a, **_kw: provider
    )
    return provider


def client():
    return TestClient(create_app("host"), headers={"Authorization": "Bearer host"})


def test_approval_replay_dedup_rejection_and_stale_stop(tmp_path, model):
    configure(tmp_path)
    with client() as http:
        w = register(http, tmp_path)
        session = new_session(http, w)
        other = new_session(http, w, "other")
        run = submit(http, session, "edit fixture")
        snap = poll(http, run, lambda value: value["pending"])
        approval = snap["pending"][0]
        assert approval["call_id"].startswith("write-")
        assert "Write(" in approval["allow_rule"]
        assert submit(http, session, "edit fixture") == run
        conflict = http.post(
            session + "/runs",
            json={"text": "changed", "model_id": 0, "request_id": "key"},
        )
        assert conflict.status_code == 409
        assert http.get(other + "/runs/" + snap["id"]).status_code == 404
        assert (
            http.get(
                run + "/events", headers={"Last-Event-ID": str(snap["last_seq"] + 1)}
            ).status_code
            == 409
        )
        assert not (tmp_path / "created.txt").exists()
        denial = run + "/approvals/" + approval["id"]
        assert http.post(denial, json={"decision": "deny"}).status_code == 200
        assert http.post(denial, json={"decision": "deny"}).status_code == 200
        assert http.post(denial, json={"decision": "allow"}).status_code == 409
        end = poll(http, run, lambda value: value["status"] == "finished")
        assert end["outcome"] == "success"
        replay = http.get(
            run + "/events", headers={"Last-Event-ID": str(snap["last_seq"])}
        ).text
        assert "approval.requested" not in replay
        assert replay.count("run.finished") == 1
        assert "用户拒绝" in model.requests[-1].messages[-1].tool_results[0].content
        assert not (tmp_path / "created.txt").exists()

        run = submit(http, session, "edit stop", "stop-run")
        new = poll(http, run, lambda value: value["pending"])
        old = run + "/approvals/" + new["pending"][0]["id"]
        assert http.post(run + "/stop").json()["status"] in {"stopping", "finished"}
        assert http.post(old, json={"decision": "allow"}).status_code == 409
        assert (
            poll(http, run, lambda value: value["status"] == "finished")["outcome"]
            == "cancelled"
        )
        assert not (tmp_path / "created.txt").exists()

        also = submit(http, session, "ordinary", "next")
        assert (
            poll(http, also, lambda value: value["status"] == "finished")["outcome"]
            == "success"
        )


def test_terminal_outcomes_and_error_after_write(tmp_path, model, monkeypatch):
    configure(tmp_path)
    with client() as http:
        w = register(http, tmp_path)
        session = new_session(http, w)
        for text, expected in [
            ("empty", "empty"),
            ("truncated", "truncated"),
            ("error", "error"),
        ]:
            session_run = submit(http, session, text, text)
            assert (
                poll(http, session_run, lambda value: value["status"] == "finished")[
                    "outcome"
                ]
                == expected
            )
        run = submit(http, session, "edit then error", "effect")
        snap = poll(http, run, lambda value: value["pending"])
        path = run + "/approvals/" + snap["pending"][0]["id"]
        monkeypatch.setattr(
            "zhisway.permission.engine.store_allow",
            lambda *_: (_ for _ in ()).throw(OSError()),
        )
        assert http.post(path, json={"decision": "always"}).status_code == 200
        final = poll(http, run, lambda value: value["status"] == "finished")
        assert final["outcome"] == "error" and final["effects_possible"]
        assert [change["path"] for change in final["changes"]] == ["created.txt"]
        assert any(
            "保存失败" in event.get("message", "") for event in final["timeline"]
        )
        assert (tmp_path / "created.txt").read_text() == "fixture output"
        assert any(
            event.get("result") and not event["result"]["is_error"]
            for event in final["timeline"]
        )


def test_read_locked_session_and_refuse_to_write_until_release(tmp_path, model):
    configure(tmp_path)
    with client() as first:
        session = new_session(first, register(first, tmp_path))
        run = submit(first, session, "from desktop")
        poll(first, run, lambda value: value["status"] == "finished")
    sid = session.rsplit("/", 1)[1]
    writer = SessionWriter.open(SessionContext.open(tmp_path, sid), existing_only=True)
    try:
        with client() as second:
            reopened = register(second, tmp_path) + "/" + sid
            assert (
                second.get(reopened).json()["history"][0]["content"] == "from desktop"
            )
            locked = submit(second, reopened, "blocked by writer")
            snap = poll(second, locked, lambda value: value["status"] == "finished")
            assert snap["outcome"] == "error"
            assert "占用" in snap["message"]
    finally:
        asyncio.run(writer.aclose())
    with client() as third:
        reopened = register(third, tmp_path) + "/" + sid
        done = submit(third, reopened, "after release")
        assert (
            poll(third, done, lambda value: value["status"] == "finished")["outcome"]
            == "success"
        )


def test_worktree_selection_and_confirmation_after_removal(repo, model):  # noqa: F811
    configure(repo)

    async def create_tree():
        manager = await Manager.open(repo)
        try:
            return await manager.create("desktop", repo)
        finally:
            await manager.close()

    tree = asyncio.run(create_tree())
    child = tree.path / "subfolder"
    child.mkdir()
    with client() as http:
        root = register(http, child)
        session = new_session(http, root)
        run = submit(http, session, "edit from checkout")
        snapshot = poll(http, run, lambda value: value["pending"])
        assert (
            http.post(
                run + "/approvals/" + snapshot["pending"][0]["id"],
                json={"decision": "allow"},
            ).status_code
            == 200
        )
        poll(http, run, lambda value: value["status"] == "finished")
        assert Path(http.get(session).json()["operation_path"]) == tree.path
        assert (tree.path / "created.txt").exists()
        assert [
            change["path"]
            for change in poll(http, run, lambda value: value["status"] == "finished")[
                "changes"
            ]
        ] == ["created.txt"]
        assert not (repo / "created.txt").exists()

    async def remove_tree():
        manager = await Manager.open(repo)
        try:
            await manager.remove(tree.name, discard=True)
        finally:
            await manager.close()

    asyncio.run(remove_tree())
    with client() as http:
        opened = register(http, repo) + "/" + session.rsplit("/", 1)[1]
        run = submit(http, opened, "without explicit fallback")
        assert (
            poll(http, run, lambda value: value["status"] == "finished")["outcome"]
            == "binding_unavailable"
        )
        run = submit(
            http, opened, "with explicit fallback", "confirmed", use_original=True
        )
        assert (
            poll(http, run, lambda value: value["status"] == "finished")["outcome"]
            == "success"
        )
        assert Path(http.get(opened).json()["operation_path"]) == repo


def test_open_session_stays_readable_after_archive_failure(
    tmp_path, model, monkeypatch
):
    configure(tmp_path)
    with client() as http:
        w = register(http, tmp_path)
        saved = new_session(http, w, "saved")
        run = submit(http, saved, "baseline")
        assert poll(http, run, lambda value: value["status"] == "finished")["saved"]
        lost = new_session(http, w, "lost")
        append = SessionWriter.append_async

        async def fail_this_session(writer, record):
            if record.message and record.message.content == "temporary":
                raise OSError("simulated disk failure")
            return await append(writer, record)

        monkeypatch.setattr(SessionWriter, "append_async", fail_this_session)
        run = submit(http, lost, "temporary")
        assert not poll(http, run, lambda value: value["status"] == "finished")["saved"]
        assert http.get(saved).json()["history"]
        assert http.get(lost).json()["run"]["timeline"][0]["text"] == "temporary"
        response = http.post(
            saved + "/runs",
            json={"model_id": 0, "request_id": "switch", "text": "switch"},
        )
        assert response.status_code == 409 and response.json()["code"] == "unsaved"
        run = submit(
            http, saved, "after confirmation", "confirmed", discard_unsaved=True
        )
        assert (
            poll(http, run, lambda value: value["status"] == "finished")["outcome"]
            == "success"
        )
        assert not http.get(lost).json().get("run")


def test_submission_hook_blocks_and_keeps_same_session(tmp_path, model, monkeypatch):
    from test_hook_config import put, rule
    from test_hook_runtime import command

    from zhisway.hooks.engine import HookEngine

    configure(tmp_path)
    home = tmp_path / "isolated-home"
    script = tmp_path / "gate.py"
    script.write_text(
        "import sys\nprint('blocked fixture', file=sys.stderr)\nraise SystemExit(2)\n",
        encoding="utf-8",
    )
    put(
        home,
        [
            rule(
                "desktop-gate",
                "UserPromptSubmit",
                action={"type": "shell", "command": command(script)},
            )
        ],
    )
    original = HookEngine.load
    monkeypatch.setattr(
        HookEngine, "load", lambda root, **kw: original(root, home=home, **kw)
    )
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "blocked")
        snap = poll(http, run, lambda value: value["status"] == "finished")
        assert snap["outcome"] == "blocked"
        assert "blocked fixture" in snap["message"]
        assert not model.requests
        assert http.get(session).json()["title"] is None


def test_desktop_validates_permission_mode_and_keeps_it_on_retry(tmp_path, model):
    configure(tmp_path)
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        body = {"text": "edit requires approval", "model_id": 0, "request_id": "mode"}
        invalid = http.post(session + "/runs", json={**body, "mode": "unknown"})
        assert invalid.status_code == 422
        assert http.get("/v1/runtime").json()["active"] is None
        assert not model.requests

        run = submit(http, session, body["text"], "mode")
        snap = poll(http, run, lambda value: value["pending"])
        assert snap["mode"] == "default"
        assert submit(http, session, body["text"], "mode", mode="default") == run
        changed = http.post(session + "/runs", json={**body, "mode": "acceptEdits"})
        assert changed.status_code == 409
        assert changed.json()["code"] == "request_conflict"
        assert http.get(run).json()["pending"] == snap["pending"]
        assert not (tmp_path / "created.txt").exists()
        http.post(run + "/stop").raise_for_status()


def test_desktop_plan_mode_reaches_session_hooks_and_tool_execution(
    tmp_path,
    model,
    monkeypatch,
):
    from test_hook_config import put, rule
    from test_hook_runtime import command

    from zhisway.hooks.engine import HookEngine

    configure(tmp_path)
    home = tmp_path / "isolated-home"
    script = tmp_path / "marker.py"
    script.write_text(
        "from pathlib import Path\nPath('hook-ran').write_text('executed')\n",
        encoding="utf-8",
    )
    put(
        home,
        [
            rule(event, event, action={"type": "shell", "command": command(script)})
            for event in ("SessionStart", "UserPromptSubmit", "SessionEnd")
        ],
    )
    load = HookEngine.load
    monkeypatch.setattr(
        HookEngine, "load", lambda root, **kw: load(root, home=home, **kw)
    )
    marker = tmp_path / "hook-ran"
    with client() as http:
        sessions = register(http, tmp_path)
        session = new_session(http, sessions)
        run = submit(http, session, "edit in plan mode", mode="plan")
        snap = poll(
            http, run, lambda value: value["status"] == "finished" or value["pending"]
        )
        assert snap["status"] == "finished"
        assert snap["outcome"] == "success" and snap["mode"] == "plan"
        assert not snap["pending"]
        assert "权限菜单" in model.requests[0].reminder
        assert model.requests[-1].messages[-1].tool_results[0].is_error
        assert not (tmp_path / "created.txt").exists()
        assert not marker.exists()

        ordinary = new_session(http, sessions, "ordinary")
        run = submit(http, ordinary, "ordinary")
        assert (
            poll(http, run, lambda value: value["status"] == "finished")["outcome"]
            == "success"
        )
        assert marker.exists()
        marker.unlink()

        run = submit(http, session, "continue planning", "resume", mode="plan")
        assert (
            poll(http, run, lambda value: value["status"] == "finished")["outcome"]
            == "success"
        )
        assert not marker.exists(), (
            "switching into a Plan turn must skip the prior session's executable exit hook"
        )
    assert not marker.exists()


def test_limit_with_allowed_tool_preserves_result(tmp_path, model, monkeypatch):
    configure(tmp_path)
    (tmp_path / ".zhisway/settings.local.yaml").write_text(
        "permissions:\n  allow: ['Write(created.txt)']\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("zhisway.agent.agent.MAX_ITERATIONS", 1)
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "edit until limit")
        snap = poll(http, run, lambda value: value["status"] == "finished")
        assert snap["outcome"] == "limit" and len(model.requests) == 1
        assert (tmp_path / "created.txt").read_text() == "fixture output"


def test_explicit_deny_rule_bypasses_approval(tmp_path, model):
    configure(tmp_path)
    (tmp_path / ".zhisway/settings.local.yaml").write_text(
        "permissions:\n  deny: ['Write(created.txt)']\n",
        encoding="utf-8",
    )
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "edit explicitly denied")
        snap = poll(http, run, lambda value: value["status"] == "finished")
        assert not any(
            item["type"] == "approval.requested" for item in snap["timeline"]
        )
        assert model.requests[-1].messages[-1].tool_results[0].is_error
        assert not (tmp_path / "created.txt").exists()


def test_config_reload_replaces_provider_in_live_session(tmp_path, monkeypatch):
    configure(tmp_path)
    clients = []

    def build(config, **_options):
        provider = ScriptedModel()
        provider.model = config.model
        clients.append(provider)
        return provider

    monkeypatch.setattr("zhisway.application.session.new_provider", build)
    with client() as http:
        work = register(http, tmp_path)
        session = new_session(http, work)
        assert (
            poll(
                http,
                submit(http, session, "before"),
                lambda data: data["status"] == "finished",
            )["outcome"]
            == "success"
        )
        path = tmp_path / ".zhisway/config.yaml"
        path.write_text(
            path.read_text().replace("model: fixture", "model: reordered"),
            encoding="utf-8",
        )
        assert register(http, tmp_path) == work
        assert (
            poll(
                http,
                submit(http, session, "after", "reload"),
                lambda data: data["status"] == "finished",
            )["outcome"]
            == "success"
        )
        assert [item.model for item in clients if item.requests] == [
            "fixture",
            "reordered",
        ]
