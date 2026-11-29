import asyncio
from contextlib import aclosing

import httpx2 as httpx
import pytest

from zhisway.config import ProviderConfig
from zhisway.llm import (
    Message,
    PromptTooLongError,
    ProviderError,
    Request,
    new_provider,
)


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (
            {"error": {"code": "context_length_exceeded", "message": "safe fixture"}},
            PromptTooLongError,
        ),
        (
            {
                "error": {
                    "type": "invalid_request_error",
                    "message": "Prompt is too long",
                }
            },
            PromptTooLongError,
        ),
        (
            {
                "error": {
                    "type": "invalid_request_error",
                    "message": "Unrelated fixture",
                }
            },
            ProviderError,
        ),
    ],
)
def test_sdk_context_error_is_normalized_and_private(
    monkeypatch, protocol, response, expected
):
    from anthropic import AsyncAnthropic
    from openai import AsyncOpenAI

    from zhisway.llm import anthropic_provider, openai_provider

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(400, json=response))
    )
    if protocol == "openai":
        monkeypatch.setattr(
            openai_provider,
            "AsyncOpenAI",
            lambda **opts: AsyncOpenAI(http_client=client, **opts),
        )
    else:
        monkeypatch.setattr(
            anthropic_provider,
            "AsyncAnthropic",
            lambda **opts: AsyncAnthropic(http_client=client, **opts),
        )

    async def main():
        provider = new_provider(
            ProviderConfig("Fixture", protocol, "placeholder", "mock")
        )
        try:
            async with aclosing(
                provider.stream(Request([Message("user", "青禾")]))
            ) as events:
                return (await anext(events)).err
        finally:
            await provider.aclose()

    error = asyncio.run(main())
    assert type(error) is expected
    assert response["error"]["message"] not in str(error)
