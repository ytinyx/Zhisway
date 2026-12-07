import json
import os
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from desktop_support import configure
from fastapi.testclient import TestClient

from zhisway.desktop_api.app import create_app
from zhisway.llm.call_log import ModelCallLog


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    configure(root)
    with TestClient(
        create_app("desktop-test"), headers={"Authorization": "Bearer desktop-test"}
    ) as client:
        yield client, root, register_logs(client, root)


def register_logs(client, root):
    response = client.post("/v1/workspaces", json={"path": str(root)})
    response.raise_for_status()
    return "/v1/workspaces/" + response.json()["id"] + "/runtime-logs"


def log_path(root, number):
    directory = root / ".zhisway" / "logs"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"model-calls-{number:032x}.jsonl"


def json_line(row):
    return (json.dumps(row) + "\n").encode()


def first_model(response):
    response.raise_for_status()
    return response.json()["entries"][0]["model"]


def test_runtime_logs_require_auth_and_registered_workspace(workspace):
    client, _, target = workspace
    assert client.get(target, headers={"Authorization": ""}).status_code == 401
    assert client.get("/v1/workspaces/unknown/runtime-logs").status_code == 404
    assert client.get(target).json() == {"entries": [], "limited": False}


def test_runtime_logs_project_known_fields_and_mask_workspace_credentials(workspace):
    client, root, target = workspace
    key = "local-only-placeholder"
    path = log_path(root, 1)
    path.write_bytes(
        json_line(
            {
                "time": "2026-09-03T09:45:00+08:00",
                "provider": "provider-" + key,
                "model": "model",
                "protocol": "openai",
                "purpose": "chat",
                "status": "success",
                "latency_ms": 0,
                "first_text_ms": 0,
                "tokens": {"prompt_tokens": 13, "completion_tokens": 0},
                "tool_calls": [
                    {"name": "read_file", "arguments": {"path": "private.txt"}},
                    {"name": key, "arguments": {"command": "private-command"}},
                    {"name": True},
                ],
                "messages_digest": "private-digest",
                "messages": ["private-user-text"],
                "output": "private-model-text",
            }
        )
        + json_line(
            {
                "time": "2026-09-03T02:50:00+00:00",
                "model": "legacy",
                "status": "failed",
                "error_type": "error-" + key,
                "error_stage": "waiting",
                "tokens": {"prompt_tokens": True, "completion_tokens": -5},
            }
        )
    )
    response = client.get(target)
    response.raise_for_status()
    latest, first = response.json()["entries"]
    assert response.json()["limited"] is False
    assert key not in response.text and "private-" not in response.text
    latest_id = latest.pop("id")
    first_id = first.pop("id")
    assert latest_id and first_id and latest_id != first_id
    assert latest == {
        "time": "2026-09-03T02:50:00+00:00",
        "provider": None,
        "model": "legacy",
        "protocol": None,
        "purpose": None,
        "status": "failed",
        "latency_ms": None,
        "first_text_ms": None,
        "prompt_tokens": None,
        "completion_tokens": None,
        "error_type": "error-[redacted]",
        "error_stage": "waiting",
        "tool_names": [],
    }
    assert first == {
        "time": "2026-09-03T09:45:00+08:00",
        "provider": "provider-[redacted]",
        "model": "model",
        "protocol": "openai",
        "purpose": "chat",
        "status": "success",
        "latency_ms": 0,
        "first_text_ms": 0,
        "prompt_tokens": 13,
        "completion_tokens": 0,
        "error_type": None,
        "error_stage": None,
        "tool_names": ["read_file", "[redacted]"],
    }


def test_runtime_logs_read_the_existing_model_call_writer(workspace):
    client, root, target = workspace
    writer = ModelCallLog(root)
    call = writer.begin(provider="fixture", protocol="openai", model="real-log")
    call.on_text()
    call.add_usage(9, 3, complete=True)
    call.finish("success")
    writer.close()

    response = client.get(target)
    assert first_model(response) == "real-log"
    assert response.json()["entries"][0]["prompt_tokens"] == 9


def test_runtime_logs_read_legacy_tool_names(workspace):
    client, root, target = workspace
    log_path(root, 1).write_bytes(
        json_line(
            {"model": "old", "tool_calls": ["read_file", "local-only-placeholder"]}
        )
    )
    response = client.get(target)
    response.raise_for_status()
    assert response.json()["entries"][0]["tool_names"] == ["read_file", "[redacted]"]


def test_runtime_logs_only_read_registered_root_and_matching_files(workspace, tmp_path):
    client, root, target = workspace
    other_root = tmp_path / "elsewhere"
    log_path(other_root, 2).write_bytes(json_line({"model": "other"}))
    other_target = register_logs(client, other_root)
    path = log_path(root, 1)
    path.write_bytes(json_line({"model": "original"}))
    path.with_name("model-calls-backup.jsonl").write_bytes(
        json_line({"model": "backup"})
    )
    path.with_name("notes.jsonl").write_bytes(json_line({"model": "foreign"}))
    log_path(root, 3).mkdir()

    response = client.get(target, params={"path": str(other_root)})
    assert [entry["model"] for entry in response.json()["entries"]] == ["original"]
    assert first_model(client.get(other_target)) == "other"


def test_runtime_logs_sort_times_across_files_and_keep_ids_after_appending(workspace):
    client, root, target = workspace
    current = log_path(root, 1)
    current.write_bytes(
        json_line({"time": "2026-09-03T08:00:00+08:00", "model": "older"})
        + json_line({"time": "2026-09-03T09:00:00+08:00", "model": "tie"})
    )
    previous = log_path(root, 2)
    previous.write_bytes(json_line({"time": "2026-09-03T00:30:00Z", "model": "middle"}))
    os.utime(previous, (2_000_000_000, 2_000_000_000))
    initial = client.get(target).json()["entries"]
    assert [entry["model"] for entry in initial] == ["tie", "middle", "older"]

    with current.open("ab") as file:
        file.write(json_line({"time": "2026-09-03T01:00:00Z", "model": "new tie"}))
    assert [entry["model"] for entry in client.get(target).json()["entries"]] == [
        "new tie",
        "tie",
        "middle",
        "older",
    ]
    assert client.get(target).json()["entries"][1:] == initial


def test_runtime_logs_skip_malformed_and_unterminated_rows(workspace):
    client, root, target = workspace
    log_path(root, 1).write_bytes(
        b"{broken\n[]\n{}\n\xff\n"
        + json_line(
            {"model": "readable", "time": "invalid", "tool_calls": {"name": "bad"}}
        )
        + b'{"model":"incomplete"}'
    )
    response = client.get(target)
    assert first_model(response) == "readable"
    assert len(response.json()["entries"]) == 1
    assert response.json()["entries"][0]["time"] is None
    assert response.json()["entries"][0]["tool_names"] == []
    assert response.json()["limited"] is False


def test_runtime_logs_returns_at_most_150_recent_records(workspace):
    client, root, target = workspace
    path = log_path(root, 1)
    path.write_bytes(b"".join(json_line({"model": str(index)}) for index in range(150)))
    full = client.get(target).json()
    assert full["limited"] is False
    assert len(full["entries"]) == 150

    with path.open("ab") as file:
        file.write(json_line({"model": "150"}))
    response = client.get(target).json()
    assert response["limited"] is True
    assert [entry["model"] for entry in response["entries"]] == [
        str(index) for index in range(150, 0, -1)
    ]


def test_runtime_logs_read_only_recent_files(workspace):
    client, root, target = workspace
    for index in range(17):
        path = log_path(root, index)
        path.write_bytes(json_line({"model": str(index)}))
        os.utime(path, (1_700_000_000 + index, 1_700_000_000 + index))
    first = client.get(target).json()
    assert first["limited"] is True
    assert [entry["model"] for entry in first["entries"]] == [
        str(index) for index in range(16, 0, -1)
    ]


def test_runtime_logs_read_only_bounded_tails_and_skip_cut_prefix(workspace):
    client, root, target = workspace
    path = log_path(root, 1)
    inside = json_line({"model": "inside tail"})
    boundary = json_line({"model": "truncated prefix"})
    prefix = json_line({"model": "outside tail"}) + b"prefix of a corrupt line "
    padding = b" " * (256 * 1024 - len(boundary) - len(inside) - 1) + b"\n"
    path.write_bytes(prefix + boundary + padding + inside)

    response = client.get(target).json()
    assert response["limited"] is True
    assert [entry["model"] for entry in response["entries"]] == ["inside tail"]


def test_runtime_logs_map_read_errors_without_exposing_paths(workspace, monkeypatch):
    client, root, target = workspace
    path = log_path(root, 1)
    path.write_bytes(json_line({"model": "unreadable"}))
    original = Path.lstat

    def inaccessible(candidate):
        if candidate == path.parent:
            raise PermissionError(f"permission denied for {candidate}")
        return original(candidate)

    monkeypatch.setattr(Path, "lstat", inaccessible)
    response = client.get(target)
    assert response.status_code == 403
    assert response.json() == {
        "code": "runtime_logs_unavailable",
        "message": "无法读取运行日志。",
    }


def test_runtime_logs_ignore_linked_files_and_directories(workspace, tmp_path):
    client, root, target = workspace
    outside = tmp_path / "outside"
    original = log_path(outside, 1)
    original.write_bytes(json_line({"model": "outside"}))
    local = log_path(root, 2)
    local.write_bytes(json_line({"model": "local"}))
    hardlink = log_path(root, 1)
    os.link(original, hardlink)
    assert [entry["model"] for entry in client.get(target).json()["entries"]] == [
        "local"
    ]
    hardlink.unlink()

    try:
        hardlink.symlink_to(original)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"Creating symbolic links is unavailable: {error}")
    assert [entry["model"] for entry in client.get(target).json()["entries"]] == [
        "local"
    ]
    hardlink.unlink()
    local.unlink()
    local.parent.rmdir()
    local.parent.symlink_to(original.parent, target_is_directory=True)
    assert client.get(target).json() == {"entries": [], "limited": False}
