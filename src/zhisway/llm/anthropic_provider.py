import asyncio
from collections.abc import AsyncGenerator

from anthropic import APIConnectionError, APIStatusError, AsyncAnthropic

from ..config import ProviderConfig
from ..prompt import SYSTEM_PROMPT
from . import Message, StreamEvent, make_provider_error


class AnthropicProvider:
    def __init__(self, cfg: ProviderConfig) -> None:
        self.name = cfg.name
        self.model = cfg.model
        self._thinking = cfg.thinking
        self._client = AsyncAnthropic(
            api_key=cfg.api_key,
            base_url=cfg.base_url or "https://api.anthropic.com",
            max_retries=0,
        )

    async def stream(
        self, messages: list[Message]
    ) -> AsyncGenerator[StreamEvent, None]:
        params = {
            "model": self.model,
            "max_tokens": 4096,
            "system": SYSTEM_PROMPT,
            "messages": [
                {"role": message.role, "content": message.content}
                for message in messages
            ],
        }
        if self._thinking:
            params["thinking"] = {"type": "enabled", "budget_tokens": 2048}

        try:
            async with self._client.messages.stream(**params) as response:
                async for event in response:
                    if (
                        event.type == "content_block_delta"
                        and event.delta.type == "text_delta"
                        and event.delta.text
                    ):
                        yield StreamEvent(text=event.delta.text)
        except asyncio.CancelledError:
            raise
        except APIStatusError as error:
            yield StreamEvent(err=make_provider_error(error.status_code))
        except (APIConnectionError, OSError):
            yield StreamEvent(err=make_provider_error(None, network=True))
        # Compatible endpoints can also raise errors outside the SDK's own classes.
        except Exception:  # noqa: BLE001
            yield StreamEvent(err=make_provider_error(None))
        else:
            yield StreamEvent(done=True)

    async def aclose(self) -> None:
        await self._client.close()
