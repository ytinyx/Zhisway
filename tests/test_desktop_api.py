import asyncio

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from zhisway.desktop_api.app import create_app
from zhisway.desktop_api.runs import Run, TextRedactor


def test_auth_workspace_and_idempotent_creation(tmp_path):
    with TestClient(create_app("local-only")) as client:
        assert client.get("/v1/health").status_code == 401
        client.headers["Authorization"] = "Bearer local-only"
        assert client.get("/v1/health").json()["ready"]
        workspace = client.post("/v1/workspaces", json={"path": str(tmp_path)}).json()
        assert workspace["models"] == []
        path = f"/v1/workspaces/{workspace['id']}/sessions"
        assert client.get(path).json() == []
        one = client.post(path, json={"request_id": "draft"})
        two = client.post(path, json={"request_id": "draft"})
        assert one.status_code == 200 and one.json() == two.json()
        session = one.json()["id"]
        assert client.get(f"{path}/{session}").json()["history"] == []
        assert client.get(f"{path}/invalid").status_code == 404


def test_bounded_events_and_snapshot_use_same_cursor():
    async def run():
        state = Run("workspace", "session", "run", "question", 0, buffer_size=2)
        for index in range(3):
            state.emit("notice", message=str(index))
        assert state.expired(0)
        assert [event["seq"] for event in state.events if event["seq"] > 1] == [2, 3]
        assert state.snapshot()["last_seq"] == 3

    asyncio.run(run())


def test_stream_redacts_secret_split_across_chunks():
    redact = TextRedactor(("abc-secret",))
    assert redact.push("hello abc-") == "hello "
    assert redact.push("secret, world") == "[redacted], world"
    assert redact.flush() == ""
