import json
import sys
from base64 import b64encode

import pytest

pytest.importorskip("fastapi")
from desktop_support import ScriptedModel, configure, new_session, poll, submit
from fastapi.testclient import TestClient

from zhisway.desktop_api.app import create_app
from zhisway.desktop_api.provider_credentials import protect
from zhisway.llm import StreamEvent

CATALOG = "/v1/model-providers"
HEADERS = {"Authorization": "Bearer desktop-test"}
TEST_KEY = "provider-key-for-desktop-test"
RETIRED_KEY = "retired-key-for-desktop-test"


def provider(**overrides):
    return {
        "name": "Fixture endpoint",
        "protocol": "openai",
        "base_url": "https://fixture.invalid/v1",
        "api_key": TEST_KEY,
        "models": [
            {"model": "first", "name": "First model", "context_window": 16384},
            {"model": "second", "reasoning": True},
        ],
        **overrides,
    }


def add_provider(client, **overrides):
    response = client.post(CATALOG, json=provider(**overrides))
    response.raise_for_status()
    assert TEST_KEY not in response.text
    return response.json()["providers"][-1]


def test_provider_crud_default_and_key_edits():
    with TestClient(create_app("desktop-test")) as client:
        assert client.post(CATALOG, json=provider()).status_code == 401
        client.headers.update(HEADERS)
        saved = add_provider(client)
        target = f"{CATALOG}/{saved['id']}"
        assert saved["has_api_key"]
        assert [entry["model"] for entry in saved["models"]] == ["first", "second"]
        assert [entry["context_window_override"] for entry in saved["models"]] == [
            16384,
            0,
        ]

        selection = {"provider_id": saved["id"], "model": "second"}
        response = client.put(f"{CATALOG}/default", json=selection)
        assert response.status_code == 200
        assert response.json()["default_model"] == selection

        changes = provider(name="Renamed", base_url="https://fixture.invalid/v1/")
        changes.pop("api_key")
        response = client.patch(target, json=changes)
        assert response.status_code == 200
        assert response.json()["providers"][0]["has_api_key"]
        changes["base_url"] = "https://different.invalid/v1"
        assert client.patch(target, json=changes).status_code == 422
        changes["base_url"] = "http://127.0.0.1:9000/v1"
        assert client.patch(target, json=changes).status_code == 422
        changes.update(api_key="", models=[{"model": "first"}])
        response = client.patch(target, json=changes)
        assert response.status_code == 200
        assert not response.json()["providers"][0]["has_api_key"]
        assert response.json()["default_model"] is None

        response = client.delete(target)
        assert response.status_code == 200
        assert response.json() == {"providers": [], "default_model": None}


@pytest.mark.parametrize(
    ("overrides", "error_code"),
    [
        ({"base_url": "https://provider:password@fixture.invalid/v1"}, "provider_url"),
        ({"base_url": "https://api.deepseek.com/v1"}, "provider_reasoning"),
        ({"base_url": "https://api.deepseek.com/beta"}, "provider_reasoning"),
        ({"base_url": "https://api.xiaomimimo.com/v1"}, "provider_reasoning"),
        ({"protocol": "anthropic"}, "provider_reasoning"),
        ({"api_key": "", "base_url": "https://fixture.invalid"}, "provider_key"),
        ({"models": [{"model": "one"}, {"model": "one"}]}, "provider_models"),
    ],
)
def test_invalid_provider_settings_are_rejected(overrides, error_code):
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        response = client.post(CATALOG, json=provider(**overrides))
        assert response.status_code == 422
        assert response.json()["code"] == error_code
        assert TEST_KEY not in response.text
        assert client.get(CATALOG).json()["providers"] == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_saved_mimo_generic_levels_upgrade_to_native_model_capability(tmp_path):
    old = provider(
        id="saved-mimo",
        base_url="https://api.xiaomimimo.com/v1",
        models=[{"model": "mimo-v2.6-pro", "reasoning": True}],
    )
    archive = json.dumps({"providers": [old]}).encode()
    (tmp_path / "model-providers.dpapi").write_bytes(
        b64encode(protect(archive, encrypt=True))
    )
    with TestClient(
        create_app("desktop-test", profile_dir=tmp_path), headers=HEADERS
    ) as client:
        model = client.get(CATALOG).json()["providers"][0]["models"][0]
        assert model["reasoning_mode"] == "auto"
        assert model["reasoning_levels"] == ["off", "on"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_desktop_profile_encrypts_and_reopens_catalog(tmp_path):
    with TestClient(
        create_app("desktop-test", profile_dir=tmp_path), headers=HEADERS
    ) as client:
        saved = add_provider(client)
        assert (
            client.put(
                f"{CATALOG}/default",
                json={
                    "provider_id": saved["id"],
                    "model": "first",
                },
            ).status_code
            == 200
        )

    protected = tmp_path / "model-providers.dpapi"
    assert TEST_KEY.encode() not in protected.read_bytes()
    with TestClient(
        create_app("desktop-test", profile_dir=tmp_path), headers=HEADERS
    ) as client:
        response = client.get(CATALOG)
        assert response.json()["providers"] == [saved]
        assert response.json()["default_model"]["model"] == "first"
        assert TEST_KEY not in response.text


def test_unreadable_catalog_stays_intact_and_keeps_yaml_models(tmp_path):
    protected = tmp_path / "model-providers.dpapi"
    protected.write_bytes(b"unreadable payload")
    configure(tmp_path)
    with TestClient(
        create_app("desktop-test", profile_dir=tmp_path), headers=HEADERS
    ) as client:
        assert client.get(CATALOG).status_code == 503
        assert client.post(CATALOG, json=provider()).status_code == 503
        workspace = client.post("/v1/workspaces", json={"path": str(tmp_path)}).json()
        assert [item["model"] for item in workspace["models"]] == ["fixture"]
    assert protected.read_bytes() == b"unreadable payload"


def test_desktop_runtime_uses_stable_model_and_selected_reasoning(
    tmp_path, monkeypatch
):
    calls = []

    class EchoModel(ScriptedModel):
        async def stream(self, request):
            message = next(
                item for item in reversed(request.messages) if item.role == "user"
            )
            yield StreamEvent(text=message.content, done=True, finish_reason="stop")

    def build_provider(config, **kwargs):
        calls.append(config)
        instance = EchoModel()
        instance.name, instance.model = config.name, config.model
        return instance

    monkeypatch.setattr("zhisway.application.session.new_provider", build_provider)
    configure(tmp_path)
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        workspace = client.post("/v1/workspaces", json={"path": str(tmp_path)}).json()
        workspace_url = f"/v1/workspaces/{workspace['id']}"
        old_key = workspace["models"][0]["key"]
        add_provider(client, api_key=RETIRED_KEY)
        main = add_provider(client, name="Second endpoint")
        selected = {"provider_id": main["id"], "model": "second"}
        assert client.put(f"{CATALOG}/default", json=selected).status_code == 200
        workspace = client.get(workspace_url).json()
        assert workspace["models"][0]["key"] == old_key
        assert workspace["default_model_id"] == 4
        selected_key = workspace["models"][4]["key"]
        removed_key = workspace["models"][1]["key"]
        obsolete = client.get(CATALOG).json()["providers"][0]["id"]
        assert client.delete(f"{CATALOG}/{obsolete}").status_code == 200
        session = new_session(client, workspace_url + "/sessions")
        rejection = client.post(
            session + "/runs",
            json={
                "request_id": "invalid-reasoning",
                "text": "test",
                "model_id": 0,
                "model_key": old_key,
                "reasoning_effort": "low",
            },
        )
        assert rejection.status_code == 400
        rejection = client.post(
            session + "/runs",
            json={
                "request_id": "removed-model",
                "text": "test",
                "model_id": 0,
                "model_key": removed_key,
            },
        )
        assert rejection.status_code == 400
        run = submit(
            client,
            session,
            f"hello {TEST_KEY} and {RETIRED_KEY}",
            model_id=4,
            model_key=selected_key,
            reasoning_effort="high",
        )
        result = poll(client, run, lambda item: item["status"] == "finished")
        assert result["saved"]
        assert calls[-1].model == "second"
        assert calls[-1].api_key == TEST_KEY
        assert calls[-1].reasoning_effort == "high"
        history = client.get(session).text
        assert "hello [redacted] and [redacted]" in history
        assert TEST_KEY not in history and RETIRED_KEY not in history
