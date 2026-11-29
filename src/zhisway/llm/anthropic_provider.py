import asyncio
from collections.abc import AsyncGenerator
from typing import Literal

from anthropic import APIConnectionError, APIStatusError, AsyncAnthropic

from ..config import ProviderConfig
from ..prompt import SYSTEM_PROMPT
from . import Message, ProviderError, StreamEvent, make_provider_error
from .call_log import ModelCall, ModelCallLog


def _capture_usage(call: ModelCall, counts: dict[str, int], usage: object) -> bool:
    received_output = False
    for field in (
        "input_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
        "output_tokens",
    ):
        value = getattr(usage, field, None)
        if type(value) is int and value >= 0:
            counts[field] = value
            if field == "output_tokens":
                received_output = True

    prompt = counts.get("input_tokens")
    if prompt is not None:
        prompt += counts.get("cache_creation_input_tokens", 0)
        prompt += counts.get("cache_read_input_tokens", 0)
    call.add_usage(prompt, counts.get("output_tokens"))
    return received_output


class AnthropicProvider:
    def __init__(
        self, cfg: ProviderConfig, *, call_log: ModelCallLog | None = None
    ) -> None:
        self.name = cfg.name
        self.model = cfg.model
        self._thinking = cfg.thinking
        self._call_log = call_log
        self._client = AsyncAnthropic(
            api_key=cfg.api_key,
            base_url=cfg.base_url or "https://api.anthropic.com",
            max_retries=0,
        )

    async def stream(
        self, messages: list[Message]
    ) -> AsyncGenerator[StreamEvent, None]:
        call = (
            self._call_log.begin(
                provider=self.name, protocol="anthropic", model=self.model
            )
            if self._call_log is not None
            else None
        )
        status: Literal["success", "failed", "cancelled"] = "cancelled"
        failure: ProviderError | None = None
        usage_counts: dict[str, int] = {}
        final_output_received = False
        try:
            request_messages = [
                {"role": message.role, "content": message.content}
                for message in messages
            ]
            params = {
                "model": self.model,
                "max_tokens": 4096,
                "system": SYSTEM_PROMPT,
                "messages": request_messages,
            }
            if self._thinking:
                params["thinking"] = {"type": "enabled", "budget_tokens": 2048}
            if call is not None:
                call.prepared(request_messages)
            async with self._client.messages.stream(**params) as response:
                async for event in response:
                    if call is not None:
                        if event.type == "message_start":
                            _capture_usage(call, usage_counts, event.message.usage)
                        elif event.type == "message_delta":
                            final_output_received = _capture_usage(
                                call, usage_counts, event.usage
                            )
                        elif event.type == "message_stop":
                            call.add_usage(None, None, complete=final_output_received)
                    if (
                        event.type == "content_block_delta"
                        and event.delta.type == "text_delta"
                        and event.delta.text
                    ):
                        if call is not None:
                            call.on_text()
                        yield StreamEvent(text=event.delta.text)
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
