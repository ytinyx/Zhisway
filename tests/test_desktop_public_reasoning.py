import asyncio
import json

import httpx
import pytest
from openai import AsyncOpenAI
from test_agent import _openai_stream

from zhisway.config import ProviderConfig
from zhisway.llm import Message, Request, openai_provider


def reasoning_stream(*parts):
    first, rest = _openai_stream(text="fixture answer").split(b"\n\n", 1)
    header = json.loads(first[6:])
    for text in parts:
        chunk = header | {
            "choices": [
                {
                    "index": 0,
                    "delta": {"reasoning_content": text},
                    "finish_reason": None,
                }
            ]
        }
        first += f"\n\ndata: {json.dumps(chunk, ensure_ascii=False)}".encode()
    return first + b"\n\n" + rest


def mock_provider(monkeypatch, body, *, redirect=False):
    def respond(request):
        if redirect and request.url.host == "api.deepseek.com":
            return httpx.Response(307, headers={"Location": "https://relay.example/v1"})
        return httpx.Response(
            200, content=body, headers={"content-type": "text/event-stream"}
        )

    def sdk(**options):
        return AsyncOpenAI(
            http_client=httpx.AsyncClient(
                transport=httpx.MockTransport(respond), follow_redirects=True
            ),
            **options,
        )

    monkeypatch.setattr(openai_provider, "AsyncOpenAI", sdk)


@pytest.mark.parametrize(
    ("base", "redirect", "opt_in", "expected"),
    [
        ("https://api.deepseek.com", False, True, "model trace"),
        ("https://api.deepseek.com/v1", False, True, "model trace"),
        ("https://api.xiaomimimo.com/v1", False, True, "model trace"),
        ("https://token-plan-cn.xiaomimimo.com/v1", False, True, "model trace"),
        ("https://api.deepseek.com", False, False, ""),
        ("https://api.deepseek.com", True, True, ""),
        ("http://api.deepseek.com", False, True, ""),
        ("https://api.deepseek.com:444", False, True, ""),
        ("https://api.deepseek.com.example/v1", False, True, ""),
        ("https://api.deepseek.com/relay", False, True, ""),
        ("https://api.xiaomimimo.com", False, True, ""),
        ("https://api.openai.com/v1", False, True, ""),
        ("https://relay.example/v1", False, True, ""),
    ],
)
def test_only_official_chat_endpoints_publish_reasoning(
    monkeypatch, base, redirect, opt_in, expected
):
    mock_provider(monkeypatch, reasoning_stream("model ", "trace"), redirect=redirect)

    async def observe():
        provider = openai_provider.OpenAIProvider(
            ProviderConfig("Fixture", "openai", "fixture-secret", "fixture-model", base)
        )
        try:
            request = Request(
                [Message("user", "hello")], include_public_reasoning=opt_in
            )
            return [item async for item in provider.stream(request)]
        finally:
            await provider.aclose()

    events = asyncio.run(observe())
    assert "".join(item.public_reasoning for item in events) == expected
    assert "".join(item.text for item in events) == "fixture answer"
    assert events[-1].done


def test_desktop_stream_bounds_and_masks_reasoning_before_answer(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from desktop_support import configure, new_session, poll, register, submit
    from test_desktop_lifecycle import client

    configure(tmp_path)
    config = tmp_path / ".zhisway" / "config.yaml"
    with config.open("a", encoding="utf-8") as text:
        text.write("    base_url: https://api.deepseek.com\n")
    mock_provider(
        monkeypatch,
        reasoning_stream("about local-only-", "placeholder\n", "甲" * 13_000),
    )
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "hello world")
        snap = poll(http, run, lambda value: value["status"] == "finished")
        assert snap["outcome"] == "success"
        response = http.get(run + "/events")
        response.raise_for_status()
        events = [
            json.loads(line[6:])
            for line in response.text.splitlines()
            if line.startswith("data: ")
        ]
        visible = "".join(e["text"] for e in events if e["type"] == "reasoning.delta")
        assert visible.startswith("about [redacted]\n")
        assert "local-only-" not in visible and "placeholder" not in visible
        assert len(visible) == 12_000
        output = [e["type"] for e in events if e["type"].endswith(".delta")]
        assert output[-1] == "assistant.delta"
        assert all(kind == "reasoning.delta" for kind in output[:-1])
        assert [
            e["text"] for e in snap["timeline"] if e["type"] == "reasoning.delta"
        ] == [visible]

    with client() as reopened:
        sessions = register(reopened, tmp_path)
        response = reopened.get(sessions + "/" + session.rsplit("/", 1)[-1])
        response.raise_for_status()
        archived = response.json()["history"]
        assert "fixture answer" in json.dumps(archived, ensure_ascii=False)
        assert "about" not in json.dumps(archived, ensure_ascii=False)
