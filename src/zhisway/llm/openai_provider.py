import asyncio
from collections.abc import AsyncGenerator
from typing import Literal

from openai import APIConnectionError, APIStatusError, AsyncOpenAI

from ..config import ProviderConfig
from ..prompt import SYSTEM_PROMPT
from . import Message, ProviderError, StreamEvent, make_provider_error
from .call_log import ModelCallLog


class OpenAIProvider:
    def __init__(
        self, cfg: ProviderConfig, *, call_log: ModelCallLog | None = None
    ) -> None:
        self.name = cfg.name
        self.model = cfg.model
        self._call_log = call_log
        self._client = AsyncOpenAI(
            api_key=cfg.api_key,
            base_url=cfg.base_url or "https://api.openai.com/v1",
            max_retries=0,
        )

    async def stream(
        self, messages: list[Message]
    ) -> AsyncGenerator[StreamEvent, None]:
        call = (
            self._call_log.begin(
                provider=self.name, protocol="openai", model=self.model
            )
            if self._call_log is not None
            else None
        )
        status: Literal["success", "failed", "cancelled"] = "cancelled"
        failure: ProviderError | None = None
        try:
            request_messages = [{"role": "system", "content": SYSTEM_PROMPT}]
            request_messages.extend(
                {"role": message.role, "content": message.content}
                for message in messages
            )
            if call is not None:
                call.prepared(request_messages)
            response = await self._client.chat.completions.create(
                model=self.model,
                messages=request_messages,
                stream=True,
            )
            async with response as chunks:
                async for chunk in chunks:
                    choices = chunk.choices
                    if (
                        call is not None
                        and (usage := getattr(chunk, "usage", None)) is not None
                    ):
                        completion = getattr(usage, "completion_tokens", None)
                        terminal = not choices or choices[0].finish_reason is not None
                        call.add_usage(
                            getattr(usage, "prompt_tokens", None),
                            completion,
                            complete=terminal
                            and type(completion) is int
                            and completion >= 0,
                        )
                    if not choices:
                        continue
                    delta = choices[0].delta
                    if delta is not None and delta.content:
                        if call is not None:
                            call.on_text()
                        yield StreamEvent(text=delta.content)
        except asyncio.CancelledError:
            raise
        except APIStatusError as error:
            failure = make_provider_error(error.status_code)
        except (APIConnectionError, OSError):
            failure = make_provider_error(None, network=True)
        # Compatible endpoints can also raise errors outside the SDK's own classes.
        except Exception:  # noqa: BLE001
            failure = make_provider_error(None)
        else:
            status = "success"
        finally:
            if call is not None:
                if failure is None:
                    call.finish(status)
                else:
                    call.finish("failed", error_type=failure.kind)

        if failure is None:
            yield StreamEvent(done=True)
        else:
            yield StreamEvent(err=failure)

    async def aclose(self) -> None:
        await self._client.close()
