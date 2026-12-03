import httpx
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from zhisway.desktop_api import model_providers
from zhisway.desktop_api.app import create_app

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
