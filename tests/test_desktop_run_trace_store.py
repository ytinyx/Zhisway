from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from uuid import uuid4

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from zhisway.desktop_api.app import create_app
from zhisway.desktop_api.run_trace import RunTrace

DB_NAME = "run-traces.sqlite3"
HEADERS = {"Authorization": "Bearer desktop-test"}


def register(client, root):
    response = client.post("/v1/workspaces", json={"path": str(root)})
    response.raise_for_status()
    return "/v1/workspaces/" + response.json()["id"]


def create_session(client, workspace):
    response = client.post(workspace + "/sessions", json={"request_id": uuid4().hex})
    response.raise_for_status()
    return response.json()["id"]


def start_trace(root, session, **kwargs):
    run_id = uuid4().hex
    trace = RunTrace(
        root,
        run_id=run_id,
        session_id=session,
        model=kwargs.pop("model", "model"),
        operation="chat",
        **kwargs,
    )
    trace.start()
    return trace, run_id


def test_query_requires_auth_and_registered_workspace_and_reads_empty(tmp_path):
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        path = register(client, tmp_path) + "/run-traces"
        assert client.get(path, headers={"Authorization": ""}).status_code == 401
        assert client.get("/v1/workspaces/unknown/run-traces").status_code == 404
        assert client.get(path).json() == {"runs": [], "has_more": False}
        assert client.get(f"{path}/{uuid4().hex}").status_code == 404
        assert client.get(path, params={"session_id": "invalid"}).status_code == 422
        assert client.get(path, params={"offset": -1}).status_code == 422
        assert client.get(path, params={"offset": 2**63}).status_code == 422
        assert client.get(f"{path}/invalid").status_code == 422
        assert not (tmp_path / ".zhisway" / "logs" / DB_NAME).exists()


def test_trace_only_exposes_relative_tool_targets(tmp_path):
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        workspace = register(client, tmp_path)
        session = create_session(client, workspace)
        trace, run_id = start_trace(tmp_path, session)
        for index, file in enumerate(
            ("src/file.txt", "../outside.txt", "C:/outside/file.txt")
        ):
            key = str(index)
            trace.begin_step(key, kind="tool", name="read_file", target=file)
            trace.end_step(key, status="success")
        trace.finish("success")
        result = client.get(f"{workspace}/run-traces/{run_id}")
        result.raise_for_status()
        assert [step["target"] for step in result.json()["steps"]] == [
            "src/file.txt",
            "[redacted]",
            "[redacted]",
        ]


def test_completed_trace_survives_restart_and_is_scoped_to_workspace(tmp_path):
    root = tmp_path / "工作区 #1"
    root.mkdir()
    secret = "workspace-private-placeholder"
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        workspace = register(client, root)
        session = create_session(client, workspace)
        trace, run_id = start_trace(
            root, session, model="model-" + secret, secrets=(secret,)
        )
        trace.begin_step("model-1", kind="model", name="model", purpose="chat")
        trace.begin_step(
            "tool-1",
            kind="tool",
            name="read_file",
            target="file-" + secret,
            continuation=True,
        )
        trace.end_step(
            "tool-1", status="failed", duration_ms=8, error="Error-" + secret
        )
        trace.end_step("model-1", status="success", duration_ms=11)
        trace.finish("success", duration_ms=24)
        trace.start()
        trace.end_step("tool-1", status="success", duration_ms=8)
        trace.finish("error", duration_ms=31)
        trace.begin_step("too-late", kind="tool", name="read_file")

    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        path = register(client, root) + "/run-traces"
        result = client.get(path, params={"session_id": session})
        result.raise_for_status()
        (summary,) = result.json()["runs"]
        started = datetime.fromisoformat(summary["started_at"])
        assert started.tzinfo is not None
        assert summary == {
            "run_id": run_id,
            "session_id": session,
            "started_at": summary["started_at"],
            "model": "model-[redacted]",
            "operation": "chat",
            "status": "success",
            "duration_ms": 24,
            "error": None,
        }
        response = client.get(f"{path}/{run_id}")
        response.raise_for_status()
        detail = response.json()
        steps = detail.pop("steps")
        assert detail == summary
        assert [step["id"] for step in steps] == ["model-1", "tool-1"]
        assert 0 <= steps[0]["offset_ms"] <= steps[1]["offset_ms"]
        assert steps[1] == {
            "id": "tool-1",
            "kind": "tool",
            "name": "read_file",
            "purpose": None,
            "target": "file-[redacted]",
            "continuation": True,
            "offset_ms": steps[1]["offset_ms"],
            "duration_ms": 8,
            "status": "failed",
            "error": "Error-[redacted]",
            "error_stage": None,
        }
        other = tmp_path / "other"
        other.mkdir()
        other_path = register(client, other) + "/run-traces"
        assert client.get(f"{other_path}/{run_id}").status_code == 404
        assert client.get(other_path).json() == {"runs": [], "has_more": False}

    assert secret.encode() not in (root / ".zhisway" / "logs" / DB_NAME).read_bytes()


def test_unfinished_runs_and_steps_keep_unknown_duration(tmp_path):
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        workspace = register(client, tmp_path)
        session = create_session(client, workspace)
        path = workspace + "/run-traces"
        unfinished, interrupted_id = start_trace(tmp_path, session)
        unfinished.begin_step("tool-1", kind="tool", name="read_file")
        unfinished.begin_step("second", kind="model", name="model")
        unfinished.end_step("tool-1", status="success", duration_ms=7)
        cancelled, cancelled_id = start_trace(tmp_path, session)
        cancelled.begin_step("tool-1", kind="tool", name="read_file", target="x" * 1024)
        cancelled.finish("cancelled")

        interrupted = client.get(f"{path}/{interrupted_id}").json()
        assert (interrupted["status"], interrupted["duration_ms"]) == (
            "interrupted",
            None,
        )
        completed, pending = interrupted["steps"]
        assert (completed["status"], completed["duration_ms"]) == ("success", 7)
        assert (pending["status"], pending["duration_ms"]) == ("interrupted", None)
        stopped = client.get(f"{path}/{cancelled_id}").json()
        assert stopped["status"] == "cancelled"
        assert stopped["duration_ms"] >= 0
        (pending,) = stopped["steps"]
        assert pending["status"] == "cancelled"
        assert pending["duration_ms"] is None
        assert not pending["target"] or len(pending["target"]) <= 512


def test_concurrent_writes_remain_isolated_across_pages(tmp_path):
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        workspace = register(client, tmp_path)
        first, second = (create_session(client, workspace) for _ in range(2))
        path = workspace + "/run-traces"

        def write_record(index):
            session = second if index % 2 else first
            trace, run_id = start_trace(tmp_path, session)
            trace.begin_step("model-1", kind="model", name="model")
            trace.end_step("model-1", status="success", duration_ms=index)
            trace.finish("success", duration_ms=index)
            return run_id, index

        with ThreadPoolExecutor(max_workers=3) as pool:
            expected = dict(pool.map(write_record, range(45)))

        page = client.get(path).json()
        assert page["has_more"]
        next_page = client.get(path, params={"offset": len(page["runs"])}).json()
        assert not next_page["has_more"]
        runs = page["runs"] + next_page["runs"]
        ordering = [(row["started_at"], row["run_id"]) for row in runs]
        assert ordering == sorted(ordering, reverse=True)
        assert {row["run_id"]: row["duration_ms"] for row in runs} == expected
        only_first = client.get(path, params={"session_id": first}).json()
        assert len(only_first["runs"]) == 23
        assert all(row["session_id"] == first for row in only_first["runs"])
        for run_id, value in expected.items():
            detail = client.get(f"{path}/{run_id}").json()
            assert [step["duration_ms"] for step in detail["steps"]] == [value]


def test_damaged_db_is_reported_without_exposing_path_or_breaking_writes(tmp_path):
    folder = tmp_path / ".zhisway" / "logs"
    folder.mkdir(parents=True)
    db = folder / DB_NAME
    db.write_bytes(b"this is not SQLite")
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        workspace = register(client, tmp_path)
        session = create_session(client, workspace)
        trace, run_id = start_trace(tmp_path, session)
        trace.begin_step("model-1", kind="model", name="model")
        trace.end_step("model-1", status="success")
        trace.finish("success")
        response = client.get(workspace + "/run-traces")
        assert response.status_code == 503
        assert response.json()["code"] == "run_traces_unavailable"
        assert str(tmp_path) not in response.text
        assert client.get(f"{workspace}/run-traces/{run_id}").status_code == 503
        assert db.read_bytes() == b"this is not SQLite"


def test_linked_database_and_sidecars_are_rejected(tmp_path):
    root = tmp_path / "workspace"
    folder = root / ".zhisway" / "logs"
    folder.mkdir(parents=True)
    outside = tmp_path / DB_NAME
    outside.write_bytes(b"outside")
    db = folder / DB_NAME
    db.hardlink_to(outside)
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        workspace = register(client, root)
        session = create_session(client, workspace)
        path = workspace + "/run-traces"
        trace, _ = start_trace(root, session)
        trace.finish("success")
        assert client.get(path).status_code == 403
        assert outside.read_bytes() == b"outside"
        db.unlink()

        sidecar = folder / (DB_NAME + "-journal")
        sidecar.hardlink_to(outside)
        trace, _ = start_trace(root, session)
        trace.finish("success")
        assert client.get(path).status_code == 403
        assert outside.read_bytes() == b"outside"
        assert not db.exists()


def test_linked_logs_directory_is_rejected(tmp_path):
    root = tmp_path / "workspace"
    folder = root / ".zhisway" / "logs"
    folder.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        folder.symlink_to(outside, target_is_directory=True)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"directory symlinks unavailable: {error}")
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        workspace = register(client, root)
        trace, _ = start_trace(root, create_session(client, workspace))
        trace.finish("success")
        assert client.get(workspace + "/run-traces").status_code == 403
        assert not list(outside.iterdir())
