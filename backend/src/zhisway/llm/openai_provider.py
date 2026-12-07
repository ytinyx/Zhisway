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
    malformed_tool_batch,
)
from .call_log import ModelCallLog
from .reasoning import ReasoningReplay, reasoning_source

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


def _to_openai_messages(
    request: Request, *, source: str | None = None, fill_missing: bool = False
) -> list[dict[str, Any]]:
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
            continue

        data: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.tool_calls:
            data["content"] = message.content or None
            data["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.input or "{}"},
                }
                for call in message.tool_calls
            ]
        if message.role == "assistant" and source is not None:
            replay = message.reasoning_replay
            if (
                replay is not None
                and replay.source == source
                and replay.text is not None
            ):
                data["reasoning_content"] = replay.text
            elif fill_missing:
                data["reasoning_content"] = ""
            elif message.tool_calls:
                raise ProviderError("reasoning_history")
        result.append(data)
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
        self._reasoning_format = cfg.reasoning_format
        self._call_log = call_log
        endpoint = cfg.base_url or "https://api.openai.com/v1"
        self._is_deepseek = urlsplit(endpoint).hostname == "api.deepseek.com"
        self._public_reasoning_target = _public_reasoning_target(endpoint, base=True)
        self._reasoning_source = reasoning_source(
            cfg.reasoning_format, endpoint, cfg.model
        )
        self._client = AsyncOpenAI(
            api_key=cfg.api_key,
            base_url=endpoint,
            max_retries=0,
        )

    def _thinking(self, request: Request) -> bool | None:
        """Return an explicit switch for native reasoning controls or the protected default."""
        effort = self._reasoning_effort
        if self._reasoning_format not in ("deepseek", "mimo"):
            return False if self._is_deepseek and request.tools else None
        if effort in ("off", "none"):
            return False
        if effort is not None:
            return True
        if self._reasoning_format == "deepseek" and (
            request.tools or any(m.tool_calls for m in request.messages)
        ):
            return False
        if self._reasoning_format == "mimo":
            prior_calls = [
                message for message in request.messages if message.tool_calls
            ]
            if prior_calls and all(
                message.reasoning_replay is None
                or message.reasoning_replay.source != self._reasoning_source
                or message.reasoning_replay.text is None
                for message in prior_calls
            ):
                # Historical non-thinking turns have no native payload to replay.
                return False
        return None

    async def stream(self, request: Request) -> AsyncGenerator[StreamEvent, None]:
        call = (
            self._call_log.begin(
                provider=self.name,
                protocol="openai",
                model=self.model,
                purpose=request.purpose,
                continuation=request.is_tool_continuation,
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
        reasoning: list[str] = []
        source = None
        try:
            thinking = self._thinking(request)
            native_reasoning = self._reasoning_format in ("deepseek", "mimo")
            if native_reasoning and thinking is not False:
                source = self._reasoning_source
            needs_replay = request.tools or any(
                message.tool_calls for message in request.messages
            )
            request_messages = _to_openai_messages(
                request,
                source=source if needs_replay else None,
                fill_missing=self._reasoning_format == "deepseek",
            )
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
            effort = self._reasoning_effort
            if self._reasoning_format == "deepseek" and effort in (
                "low",
                "high",
                "max",
            ):
                params["reasoning_effort"] = effort
            elif (
                self._reasoning_format == "openai"
                and effort is not None
                and not self._is_deepseek
            ):
                params["reasoning_effort"] = "none" if effort == "off" else effort
            if thinking is not None:
                params["extra_body"] = {
                    "thinking": {"type": "enabled" if thinking else "disabled"}
                }
            if request.tools:
                params["tools"] = _to_openai_tools(request.tools)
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
                            cache = getattr(usage, "prompt_cache_hit_tokens", None)
                            if type(cache) is not int or cache < 0:
                                details = getattr(usage, "prompt_tokens_details", None)
                                cache = getattr(details, "cached_tokens", None)
                            cache_reported = type(cache) is int and cache >= 0
                            final_usage = Usage(
                                prompt,
                                completion,
                                cache_read=cache if cache_reported else 0,
                                input_includes_cache=True,
                                cache_read_reported=cache_reported,
                            )
                    if not choices:
                        continue
                    choice = choices[0]
                    finish_reason = choice.finish_reason or finish_reason
                    delta = choice.delta
                    if delta is not None:
                        thought = getattr(delta, "reasoning_content", None)
                        if source is not None and isinstance(thought, str):
                            reasoning.append(thought)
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
        except ProviderError as error:
            failure = error
        # Compatible endpoints can also raise errors outside the SDK's own classes.
        except Exception:  # noqa: BLE001
            failure = make_provider_error(None)
        else:
            if isinstance(finish_reason, str):
                status = "success"
            else:
                failure = ProviderError("protocol")
        finally:
            tool_batch_complete = finish_reason in ("tool_calls", "stop")
            if call is not None:
                invalid_tools = status == "success" and malformed_tool_batch(
                    calls, finish_reason, complete=tool_batch_complete
                )
                call.record_tool_calls(
                    calls
                    or (
                        ToolCall(parts.id, parts.name, "")
                        for _, parts in sorted(partial.items())
                    ),
                    complete=status == "success"
                    and tool_batch_complete
                    and not invalid_tools,
                )
                if invalid_tools:
                    call.finish(
                        "failed", error_type="protocol", error_stage="response_validation"
                    )
                elif failure is None:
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
                tool_batch_complete=tool_batch_complete,
                reasoning_replay=(
                    ReasoningReplay(source, text="".join(reasoning))
                    if source is not None and reasoning
                    else None
                ),
            )
        else:
            yield StreamEvent(err=failure)

    async def aclose(self) -> None:
        await self._client.close()
