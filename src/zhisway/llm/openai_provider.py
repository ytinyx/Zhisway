import asyncio
from collections.abc import AsyncGenerator

from openai import APIConnectionError, APIStatusError, AsyncOpenAI

from ..config import ProviderConfig
from ..prompt import SYSTEM_PROMPT
from . import Message, StreamEvent, make_provider_error


class OpenAIProvider:
    def __init__(self, cfg: ProviderConfig) -> None:
        self.name = cfg.name
        self.model = cfg.model
        self._client = AsyncOpenAI(
            api_key=cfg.api_key,
            base_url=cfg.base_url or "https://api.openai.com/v1",
            max_retries=0,
        )

    async def stream(
        self, messages: list[Message]
    ) -> AsyncGenerator[StreamEvent, None]:
        request_messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        request_messages.extend(
            {"role": message.role, "content": message.content} for message in messages
        )

        try:
            response = await self._client.chat.completions.create(
                model=self.model,
                messages=request_messages,
                stream=True,
            )
            async with response as chunks:
                async for chunk in chunks:
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    if delta is not None and delta.content:
                        yield StreamEvent(text=delta.content)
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
