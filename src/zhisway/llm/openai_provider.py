import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

from openai import APIConnectionError, APIStatusError, AsyncOpenAI

from ..config import ProviderConfig
from . import (
    ROLE_TOOL,
    ProviderError,
    Request,
    StreamEvent,
    ToolCall,
    ToolDefinition,
    Usage,
    make_provider_error,
)
from .call_log import ModelCallLog

_PUBLIC_REASONING_TARGETS = frozenset(
    {
        ("api.deepseek.com", "/chat/completions"),
        ("api.deepseek.com", "/v1/chat/completions"),
        ("api.xiaomimimo.com", "/v1/chat/completions"),
        ("token-plan-cn.xiaomimimo.com", "/v1/chat/completions"),
    }
)


def _public_reasoning_target(
    endpoint: str, *, base: bool = False
) -> tuple[str, str] | None:
    url = urlsplit(endpoint)
    host = url.hostname
    if (
        url.scheme != "https"
        or host is None
        or url.netloc.lower() not in (host, f"{host}:443")
        or url.query
        or url.fragment
    ):
        return None
    path = f"{url.path.rstrip('/')}/chat/completions" if base else url.path
    target = (host, path)
    return target if target in _PUBLIC_REASONING_TARGETS else None


def _to_openai_tools(tools: list[ToolDefinition]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.input_schema,
            },
        }
        for tool in tools
    ]


def _to_openai_messages(request: Request) -> list[dict[str, Any]]:
    prompt = "\n\n".join(
        section
        for section in (request.system.stable, request.system.environment)
        if section
    )
    result: list[dict[str, Any]] = (
        [{"role": "system", "content": prompt}] if prompt else []
    )
    for message in request.messages:
        if message.role == ROLE_TOOL:
            result.extend(
                {
                    "role": "tool",
                    "tool_call_id": item.tool_call_id,
                    "content": item.content,
                }
                for item in message.tool_results
            )
        elif message.tool_calls:
            result.append(
                {
                    "role": "assistant",
                    "content": message.content or None,
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": call.input or "{}",
                            },
                        }
                        for call in message.tool_calls
                    ],
                }
            )
        else:
            result.append({"role": message.role, "content": message.content})
    if request.reminder:
        result.append({"role": "user", "content": request.reminder})
    return result


@dataclass
class _CallParts:
    id: str = ""
    name: str = ""
    arguments: list[str] = field(default_factory=list)


class OpenAIProvider:
    def __init__(
        self, cfg: ProviderConfig, *, call_log: ModelCallLog | None = None
    ) -> None:
        self.name = cfg.name
        self.model = cfg.model
        self._reasoning_effort = cfg.reasoning_effort
        self._call_log = call_log
        endpoint = cfg.base_url or "https://api.openai.com/v1"
        self._is_deepseek = urlsplit(endpoint).hostname == "api.deepseek.com"
        self._public_reasoning_target = _public_reasoning_target(endpoint, base=True)
        self._client = AsyncOpenAI(
            api_key=cfg.api_key,
            base_url=endpoint,
            max_retries=0,
        )

    async def stream(self, request: Request) -> AsyncGenerator[StreamEvent, None]:
        call = (
            self._call_log.begin(
                provider=self.name,
                protocol="openai",
                model=self.model,
                purpose=request.purpose,
            )
            if self._call_log is not None
            else None
        )
        status: Literal["success", "failed", "cancelled"] = "cancelled"
        failure: ProviderError | None = None
        partial: dict[int, _CallParts] = {}
        calls: list[ToolCall] = []
        finish_reason = None
        final_usage = None
        try:
            request_messages = _to_openai_messages(request)
            if call is not None:
                call.prepared(request_messages)
            params: dict[str, Any] = {
                "model": self.model,
                "messages": request_messages,
                "stream": True,
                "stream_options": {"include_usage": True},
            }
            if request.max_output_tokens is not None:
                params["max_tokens"] = request.max_output_tokens
            if self._reasoning_effort is not None and not self._is_deepseek:
                params["reasoning_effort"] = self._reasoning_effort
            if request.tools:
                params["tools"] = _to_openai_tools(request.tools)
                if self._is_deepseek:
                    params["extra_body"] = {"thinking": {"type": "disabled"}}
            request.mark_dispatched()
            response = await self._client.chat.completions.create(**params)
            response_url = getattr(getattr(response, "response", None), "url", None)
            publish_reasoning = (
                request.include_public_reasoning
                and request.purpose == "chat"
                and self._reasoning_effort not in ("off", "none")
                and self._public_reasoning_target is not None
                and response_url is not None
                and _public_reasoning_target(str(response_url))
                == self._public_reasoning_target
            )
            async with response as chunks:
                async for chunk in chunks:
                    choices = chunk.choices
                    if (usage := getattr(chunk, "usage", None)) is not None:
                        prompt = getattr(usage, "prompt_tokens", None)
                        completion = getattr(usage, "completion_tokens", None)
                        terminal = not choices or choices[0].finish_reason is not None
                        complete = (
                            terminal and type(completion) is int and completion >= 0
                        )
                        if call is not None:
                            call.add_usage(prompt, completion, complete=complete)
                        if complete and type(prompt) is int and prompt >= 0:
                            details = getattr(usage, "prompt_tokens_details", None)
                            cache = getattr(details, "cached_tokens", None)
                            final_usage = Usage(
                                prompt,
                                completion,
                                cache_read=cache
                                if type(cache) is int and cache >= 0
                                else 0,
                                input_includes_cache=True,
                            )
                    if not choices:
                        continue
                    choice = choices[0]
                    finish_reason = choice.finish_reason or finish_reason
                    delta = choice.delta
                    if delta is not None:
                        thought = getattr(delta, "reasoning_content", None)
                        if publish_reasoning and isinstance(thought, str) and thought:
                            yield StreamEvent(public_reasoning=thought)
                        for fragment in delta.tool_calls or ():
                            parts = partial.setdefault(fragment.index, _CallParts())
                            parts.id = parts.id or fragment.id or ""
                            function = fragment.function
                            if function is not None:
                                parts.name = parts.name or function.name or ""
                                if function.arguments:
                                    parts.arguments.append(function.arguments)
                    if delta is not None and delta.content:
                        if call is not None:
                            call.on_text()
                        yield StreamEvent(text=delta.content)
            calls = [
                ToolCall(parts.id, parts.name, "".join(parts.arguments) or "{}")
                for _, parts in sorted(partial.items())
            ]
        except asyncio.CancelledError:
            raise
        except APIStatusError as error:
            failure = make_provider_error(error.status_code, body=error.body)
        except (APIConnectionError, OSError):
            failure = make_provider_error(None, network=True)
        # Compatible endpoints can also raise errors outside the SDK's own classes.
        except Exception:  # noqa: BLE001
            failure = make_provider_error(None)
        else:
            if isinstance(finish_reason, str):
                status = "success"
            else:
                failure = ProviderError("protocol")
        finally:
            if call is not None:
                call.record_tool_calls(
                    calls
                    or (
                        ToolCall(parts.id, parts.name, "")
                        for _, parts in sorted(partial.items())
                    ),
                    complete=status == "success"
                    and finish_reason in ("tool_calls", "stop"),
                )
                if failure is None:
                    call.finish(status)
                else:
                    call.finish("failed", error_type=failure.kind)

        if failure is None:
            if final_usage is not None:
                yield StreamEvent(usage=final_usage)
            yield StreamEvent(
                done=True,
                tool_calls=calls,
                finish_reason=finish_reason,
                tool_batch_complete=finish_reason in ("tool_calls", "stop"),
            )
        else:
            yield StreamEvent(err=failure)

    async def aclose(self) -> None:
        await self._client.close()
