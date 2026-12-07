import sys

import httpx
import pytest

pytest.importorskip("fastapi")
from desktop_support import ScriptedModel, configure, new_session, poll, submit
from fastapi.testclient import TestClient

from zhisway.compact.state import SessionContext
from zhisway.desktop_api import model_providers
from zhisway.desktop_api.app import create_app
from zhisway.llm import StreamEvent
from zhisway.llm.reasoning import ReasoningReplay

CATALOG = "/v1/model-providers"
DISCOVER = f"{CATALOG}/discover"
KEY = "discovery-test-key"
ROOT = "https://models-fixture.invalid/v1"
HEADERS = {"Authorization": "Bearer desktop-test"}


@pytest.fixture
def model_endpoint(monkeypatch):
    def attach(handler):
        client_factory = httpx.AsyncClient
        calls = []

        def receive(request):
            calls.append(request)
            return handler(request)

        def client(**kwargs):
            return client_factory(transport=httpx.MockTransport(receive), **kwargs)

        monkeypatch.setattr(model_providers.httpx, "AsyncClient", client)
        return calls

    return attach


def test_discovery_reads_ordered_unique_ids_and_does_not_save(model_endpoint):
    calls = model_endpoint(
        lambda request: httpx.Response(
            200,
            json={
                "data": [
                    {"id": "first"},
                    {"id": "second"},
                    {"id": "first"},
                    {"id": f"echo-{KEY}"},
                    {"id": "bad\nid"},
                    {"id": 5},
                    {},
                ]
            },
        )
    )
    body = {"protocol": "openai", "base_url": f"{ROOT}/", "api_key": KEY}
    with TestClient(create_app("desktop-test")) as client:
        assert client.post(DISCOVER, json=body).status_code == 401
        response = client.post(DISCOVER, json=body, headers=HEADERS)
        assert response.status_code == 200
        assert response.json() == {"models": ["first", "second"]}
        assert client.get(CATALOG, headers=HEADERS).json()["providers"] == []
    assert len(calls) == 1
    assert str(calls[0].url) == f"{ROOT}/models"
    assert calls[0].headers["Authorization"] == f"Bearer {KEY}"


def test_discovery_reuses_only_the_saved_matching_connection(model_endpoint):
    calls = model_endpoint(lambda _: httpx.Response(200, json={"data": []}))
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        record = client.post(
            CATALOG,
            json={
                "name": "Saved connection",
                "protocol": "openai",
                "base_url": ROOT,
                "api_key": KEY,
                "models": [{"model": "saved"}],
            },
        ).json()["providers"][0]
        body = {
            "protocol": "openai",
            "base_url": f"{ROOT}/",
            "provider_id": record["id"],
        }
        assert client.post(DISCOVER, json=body).json() == {"models": []}
        for changed in (
            {"base_url": "https://other.invalid"},
            {"protocol": "anthropic"},
        ):
            response = client.post(DISCOVER, json=body | changed)
            assert response.status_code == 422
            assert response.json()["code"] == "provider_key"
            assert KEY not in response.text
        assert (
            client.post(
                DISCOVER,
                json=body | {"base_url": "http://127.0.0.1:8000", "api_key": ""},
            ).status_code
            == 200
        )
    assert len(calls) == 2
    assert calls[0].headers["Authorization"] == f"Bearer {KEY}"
    assert "Authorization" not in calls[1].headers


def test_discovery_checks_anthropic_headers_and_follows_cursor(model_endpoint):
    def respond(request):
        cursor = request.url.params.get("after_id")
        body = (
            {"data": [{"id": "one"}], "has_more": True, "last_id": "one"}
            if not cursor
            else {"data": [{"id": "two"}], "has_more": False, "last_id": "two"}
        )
        return httpx.Response(200, json=body)

    calls = model_endpoint(respond)
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        response = client.post(
            DISCOVER, json={"protocol": "anthropic", "base_url": None, "api_key": KEY}
        )
        assert response.json() == {"models": ["one", "two"]}
    assert len(calls) == 2
    for request in calls:
        assert request.url.path == "/v1/models"
        assert request.url.host == "api.anthropic.com"
        assert request.headers["x-api-key"] == KEY
        assert "anthropic-version" in request.headers
        assert "Authorization" not in request.headers
    assert calls[1].url.params["after_id"] == "one"


def test_discovery_preserves_published_deepseek_efforts(model_endpoint):
    model_endpoint(
        lambda _: httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "deepseek-flash",
                        "effort": {
                            "supported_levels": ["low", "max", "bogus", "low"],
                            "default_level": "max",
                        },
                    },
                ]
            },
        )
    )
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        response = client.post(
            DISCOVER,
            json={
                "protocol": "openai",
                "base_url": "https://api.deepseek.com",
                "api_key": KEY,
            },
        )
        assert response.status_code == 200
        assert response.json() == {
            "models": ["deepseek-flash"],
            "capabilities": {
                "deepseek-flash": {
                    "reasoning_levels": ["off", "low", "max"],
                    "reasoning_source": "provider",
                    "reasoning_default": "max",
                }
            },
        }
        assert client.get(CATALOG).json()["providers"] == []


def test_custom_capabilities_are_bound_to_the_discovered_connection(model_endpoint):
    model_endpoint(
        lambda _: httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "explicit",
                        "capabilities": {
                            "reasoning": {
                                "supported": True,
                                "parameter": "reasoning_effort",
                                "effort": ["low", "max"],
                                "default": "low",
                            }
                        },
                    },
                    {
                        "id": "ambiguous",
                        "capabilities": {
                            "reasoning": {
                                "supported": True,
                                "effort": ["low"],
                            }
                        },
                    },
                    {"id": "pretend-deepseek", "effort": {"supported_levels": ["low"]}},
                ]
            },
        )
    )
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        body = {"protocol": "openai", "base_url": ROOT, "api_key": KEY}
        response = client.post(DISCOVER, json=body).json()
        assert set(response["capabilities"]) == {"explicit"}
        assert response["capabilities"]["explicit"]["reasoning_levels"] == [
            "low",
            "max",
        ]
        saved = client.post(
            CATALOG,
            json=body | {"name": "Discovered", "models": [{"model": "explicit"}]},
        ).json()["providers"][0]
        assert saved["models"][0]["reasoning_levels"] == ["low", "max"]
        changed = client.patch(
            f"{CATALOG}/{saved['id']}",
            json=body
            | {
                "api_key": "new-credential",
                "name": "Changed",
                "models": [{"model": "explicit"}],
            },
        ).json()["providers"][0]
        assert changed["models"][0]["reasoning"] is False


def test_auto_save_detects_and_refreshes_custom_provider_model(model_endpoint):
    advertised = {
        "id": "live",
        "capabilities": {
            "reasoning": {
                "supported": True,
                "parameter": "reasoning_effort",
                "effort": ["low"],
            }
        },
    }
    calls = model_endpoint(lambda _: httpx.Response(200, json={"data": [advertised]}))
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        connection = {"protocol": "openai", "base_url": ROOT, "api_key": KEY}
        draft = connection | {
            "name": "Auto",
            "models": [{"model": "live", "reasoning_mode": "auto"}],
        }
        response = client.post(CATALOG, json=draft)
        assert response.status_code == 200
        saved = response.json()["providers"][0]
        assert saved["models"][0]["reasoning_levels"] == ["low"]
        advertised.pop("capabilities")
        client.post(DISCOVER, json=connection).raise_for_status()
        response = client.patch(f"{CATALOG}/{saved['id']}", json=draft)
        assert response.json()["providers"][0]["models"][0]["reasoning"] is False
    assert len(calls) == 2


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_discovered_capability_survives_profile_restart(tmp_path, model_endpoint):
    metadata = {
        "supported": True,
        "parameter": "reasoning_effort",
        "effort": ["minimal", "high"],
    }
    calls = model_endpoint(
        lambda _: httpx.Response(
            200,
            json={"data": [{"id": "live", "capabilities": {"reasoning": metadata}}]},
        )
    )
    with TestClient(
        create_app("desktop-test", profile_dir=tmp_path), headers=HEADERS
    ) as client:
        client.post(
            CATALOG,
            json={
                "name": "Persistent",
                "protocol": "openai",
                "base_url": ROOT,
                "api_key": KEY,
                "models": [{"model": "live", "reasoning_mode": "auto"}],
            },
        ).raise_for_status()
    with TestClient(
        create_app("desktop-test", profile_dir=tmp_path), headers=HEADERS
    ) as client:
        saved = client.get(CATALOG).json()["providers"][0]["models"][0]
        assert saved["reasoning_levels"] == ["minimal", "high"]
        assert saved["reasoning_source"] == "provider"
    assert len(calls) == 1


def test_native_discovered_level_reaches_runtime_without_private_replay(
    tmp_path, monkeypatch, model_endpoint
):
    model_endpoint(
        lambda _: httpx.Response(
            200,
            json={
                "data": [
                    {"id": "deepseek-flash", "effort": {"supported_levels": ["max"]}}
                ]
            },
        )
    )
    configs = []

    class EchoModel(ScriptedModel):
        async def stream(self, _request):
            yield StreamEvent(
                text="answer",
                done=True,
                finish_reason="stop",
                reasoning_replay=ReasoningReplay(
                    source="test-provider", text="provider-private-replay"
                ),
            )

    def build_provider(config, **kwargs):
        configs.append(config)
        instance = EchoModel()
        instance.name, instance.model = config.name, config.model
        return instance

    monkeypatch.setattr("zhisway.application.session.new_provider", build_provider)
    configure(tmp_path)
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        client.post(
            CATALOG,
            json={
                "name": "Native fixture",
                "protocol": "openai",
                "base_url": "https://api.deepseek.com",
                "api_key": KEY,
                "models": [{"model": "deepseek-flash", "reasoning_mode": "auto"}],
            },
        ).raise_for_status()
        workspace = client.post("/v1/workspaces", json={"path": str(tmp_path)}).json()
        model = workspace["models"][1]
        assert model["reasoning_levels"] == ["off", "max"]
        selection = {"model_id": model["id"], "model_key": model["key"]}
        session = new_session(client, f"/v1/workspaces/{workspace['id']}/sessions")
        response = client.post(
            session + "/runs",
            json=selection
            | {"request_id": "unsupported", "text": "test", "reasoning_effort": "high"},
        )
        assert response.status_code == 400
        assert response.json()["code"] == "model_reasoning"
        run = submit(client, session, "test", reasoning_effort="max", **selection)
        result = poll(client, run, lambda item: item["status"] == "finished")
        assert result["saved"]
        assert configs[-1].reasoning_format == "deepseek"
        assert configs[-1].reasoning_effort == "max"
        history = client.get(session).text
        assert "answer" in history
        assert "provider-private-replay" not in history
        assert "reasoning_replay" not in history
        context = SessionContext.open(tmp_path, session.rsplit("/", 1)[-1])
        assert "provider-private-replay" in (
            context.session_dir / "conversation.jsonl"
        ).read_text(encoding="utf-8")


def test_catalog_fallback_uses_a_public_protocol_scoped_shard(model_endpoint):
    def respond(request):
        if request.url.host == "api.openai.com":
            return httpx.Response(
                200,
                json={"data": [{"id": "gpt-fixture"}, {"id": "gpt-responses-only"}]},
            )
        assert request.url.host == "models.dev"
        assert not ({"authorization", "x-api-key"} & set(request.headers))
        assert request.url.path.endswith("/providers/openai.json")
        assert not request.url.query
        reasoning = {"supported": True, "effort": ["low", "medium"]}
        return httpx.Response(
            200,
            json={
                "id": "openai",
                "models": {
                    "gpt-fixture": {
                        "capabilities": {"reasoning": reasoning},
                        "api": {"chat-completions": {}},
                    },
                    "gpt-responses-only": {
                        "capabilities": {"reasoning": reasoning},
                        "api": {"responses": {}},
                    },
                },
            },
        )

    calls = model_endpoint(respond)
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        body = {"protocol": "openai", "api_key": KEY}
        for _ in range(2):
            response = client.post(DISCOVER, json=body)
            assert response.status_code == 200
            assert response.json()["capabilities"] == {
                "gpt-fixture": {
                    "reasoning_levels": ["low", "medium"],
                    "reasoning_source": "catalog",
                }
            }
    assert sum(call.url.host == "models.dev" for call in calls) == 1


def test_claude_discovers_only_adaptive_thinking_efforts(model_endpoint):
    model_endpoint(
        lambda _: httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "adaptive",
                        "capabilities": {
                            "thinking": {
                                "supported": True,
                                "types": {"adaptive": {"supported": True}},
                            },
                            "effort": {
                                "supported": True,
                                "low": {"supported": True},
                                "max": {"supported": False},
                            },
                        },
                    },
                    {
                        "id": "manual-only",
                        "capabilities": {
                            "thinking": {
                                "supported": True,
                                "types": {"adaptive": {"supported": False}},
                            },
                            "effort": {"supported": True, "high": {"supported": True}},
                        },
                    },
                ]
            },
        )
    )
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        response = client.post(DISCOVER, json={"protocol": "anthropic", "api_key": KEY})
        assert response.status_code == 200
        assert response.json()["capabilities"] == {
            "adaptive": {
                "reasoning_levels": ["low"],
                "reasoning_source": "provider",
            }
        }


@pytest.mark.parametrize("kind", ["redirect", "bad_json", "rejected", "oversized"])
def test_discovery_never_surfaces_upstream_payload_or_follows_redirects(
    model_endpoint, kind
):
    def respond(_):
        match kind:
            case "redirect":
                return httpx.Response(
                    302, headers={"Location": "https://elsewhere.invalid"}
                )
            case "bad_json":
                return httpx.Response(200, text=KEY)
            case "rejected":
                return httpx.Response(403, text=KEY)
            case _:
                return httpx.Response(200, text=KEY + "x" * (1024 * 1024))

    calls = model_endpoint(respond)
    with TestClient(create_app("desktop-test"), headers=HEADERS) as client:
        response = client.post(
            DISCOVER, json={"protocol": "openai", "base_url": ROOT, "api_key": KEY}
        )
        assert response.status_code == 502
        assert KEY not in response.text
    assert len(calls) == 1
