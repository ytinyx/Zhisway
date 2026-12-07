import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Any, Literal

from anthropic import APIConnectionError, APIStatusError, AsyncAnthropic

from ..config import ProviderConfig
from . import (
    ROLE_TOOL,
    Message,
    ProviderError,
    Request,
    StreamEvent,
    ToolCall,
    ToolDefinition,
    Usage,
    make_provider_error,
    malformed_tool_batch,
)
from .call_log import ModelCall, ModelCallLog
from .reasoning import ReasoningReplay, ThinkingBlock, reasoning_source


def _to_anthropic_tools(tools: list[ToolDefinition]) -> list[dict[str, Any]]:
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.input_schema,
        }
        for tool in tools
    ]


def _tool_use(call: ToolCall) -> dict[str, Any]:
    return {
        "type": "tool_use",
        "id": call.id,
        "name": call.name,
        "input": json.loads(call.input or "{}"),
    }


def _replay_assistant(
    message: Message, replay: ReasoningReplay
) -> list[dict[str, Any]]:
    if sum(length or 0 for length in replay.layout) != len(
        message.content
    ) or replay.layout.count(None) != len(message.tool_calls):
        raise ProviderError("reasoning_history")
    content: list[dict[str, Any]] = []
    offset = 0
    calls = iter(message.tool_calls)
    for length in replay.layout:
        if length is None:
            content.append(_tool_use(next(calls)))
        else:
            content.append(
                {"type": "text", "text": message.content[offset : offset + length]}
            )
            offset += length
    for block in replay.blocks:
        content.insert(
            block.position,
            {"type": "redacted_thinking", "data": block.value}
            if block.signature is None
            else {
                "type": "thinking",
                "thinking": block.value,
                "signature": block.signature,
            },
        )
    return content


def _capture_reasoning(source: str, content: list[Any]) -> ReasoningReplay | None:
    blocks: list[ThinkingBlock] = []
    layout: list[int | None] = []
    for block in content:
        if block.type == "thinking":
            if not block.signature:
                return None
            blocks.append(
                ThinkingBlock(
                    len(blocks) + len(layout), block.thinking, block.signature
                )
            )
        elif block.type == "redacted_thinking":
            if not block.data:
                return None
            blocks.append(ThinkingBlock(len(blocks) + len(layout), block.data))
        elif block.type == "text":
            layout.append(len(block.text))
        elif block.type == "tool_use":
            layout.append(None)
    return (
        ReasoningReplay(source, blocks=tuple(blocks), layout=tuple(layout))
        if blocks
        else None
    )


def _to_anthropic_messages(
    messages: list[Message], *, source: str | None = None
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for message in messages:
        if message.role == ROLE_TOOL:
            blocks = [
                {
                    "type": "tool_result",
                    "tool_use_id": item.tool_call_id,
                    "content": item.content,
                    "is_error": item.is_error,
                }
                for item in message.tool_results
            ]
            result.append({"role": "user", "content": blocks})
        elif (
            message.role == "assistant"
            and source is not None
            and (replay := message.reasoning_replay) is not None
            and replay.source == source
            and replay.blocks
        ):
            result.append(
                {"role": "assistant", "content": _replay_assistant(message, replay)}
            )
        elif message.tool_calls:
            content: list[dict[str, Any]] = []
            if message.content:
                content.append({"type": "text", "text": message.content})
            content.extend(_tool_use(call) for call in message.tool_calls)
            result.append({"role": "assistant", "content": content})
        else:
            result.append({"role": message.role, "content": message.content})
    return result


def _request_messages(
    request: Request, *, source: str | None = None
) -> list[dict[str, Any]]:
    messages = _to_anthropic_messages(request.messages, source=source)
    if request.reminder:
        reminder = {"type": "text", "text": request.reminder}
        if messages and messages[-1]["role"] == "user":
            content = messages[-1]["content"]
            blocks = (
                [{"type": "text", "text": content}]
                if isinstance(content, str)
                else content
            )
            messages[-1]["content"] = [*blocks, reminder]
        else:
            messages.append({"role": "user", "content": [reminder]})
    return messages


def _system_blocks(request: Request) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    if request.system.stable:
        blocks.append(
            {
                "type": "text",
                "text": request.system.stable,
                "cache_control": {"type": "ephemeral"},
            }
        )
    if request.system.environment:
        blocks.append({"type": "text", "text": request.system.environment})
    return blocks


def _capture_usage(
    call: ModelCall | None, counts: dict[str, int], usage: object
) -> bool:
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

    if call is not None:
        call.add_usage(_input_total(counts), counts.get("output_tokens"))
    return received_output


def _input_total(counts: dict[str, int]) -> int | None:
    prompt = counts.get("input_tokens")
    if prompt is not None:
        prompt += counts.get("cache_creation_input_tokens", 0)
        prompt += counts.get("cache_read_input_tokens", 0)
    return prompt


class AnthropicProvider:
    def __init__(
        self, cfg: ProviderConfig, *, call_log: ModelCallLog | None = None
    ) -> None:
        self.name = cfg.name
        self.model = cfg.model
        self._thinking = cfg.thinking
        self._reasoning_effort = (
            cfg.reasoning_effort if cfg.reasoning_format == "anthropic" else None
        )
        self._call_log = call_log
        endpoint = cfg.base_url or "https://api.anthropic.com"
        self._reasoning_source = reasoning_source("anthropic", endpoint, cfg.model)
        self._client = AsyncAnthropic(
            api_key=cfg.api_key,
            base_url=endpoint,
            max_retries=0,
        )

    async def stream(self, request: Request) -> AsyncGenerator[StreamEvent, None]:
        call = (
            self._call_log.begin(
                provider=self.name,
                protocol="anthropic",
                model=self.model,
                purpose=request.purpose,
                continuation=request.is_tool_continuation,
            )
            if self._call_log is not None
            else None
        )
        status: Literal["success", "failed", "cancelled"] = "cancelled"
        failure: ProviderError | None = None
        usage_counts: dict[str, int] = {}
        final_output_received = False
        stopped = False
        finish_reason = None
        headers: dict[int, ToolCall] = {}
        fragments: dict[int, list[str]] = {}
        calls: list[ToolCall] = []
        replay = None
        try:
            effort = self._reasoning_effort
            adaptive = effort is not None and effort not in ("off", "none")
            request_messages = _request_messages(
                request, source=self._reasoning_source if adaptive else None
            )
            params = {
                "model": self.model,
                "max_tokens": request.max_output_tokens or 4096,
                "system": _system_blocks(request),
                "messages": request_messages,
            }
            if request.tools:
                params["tools"] = _to_anthropic_tools(request.tools)
            if adaptive:
                params["thinking"] = {"type": "adaptive"}
                if effort != "on":
                    params["output_config"] = {"effort": effort}
            elif (
                effort in ("off", "none")
                or request.tools
                or any(message.tool_calls for message in request.messages)
            ):
                params["thinking"] = {"type": "disabled"}
            elif self._thinking:
                params["thinking"] = {"type": "enabled", "budget_tokens": 2048}
            if call is not None:
                call.prepared(request_messages)
            request.mark_dispatched()
            async with self._client.messages.stream(**params) as response:
                async for event in response:
                    if event.type == "message_stop":
                        stopped = True
                    if (
                        event.type == "content_block_start"
                        and event.content_block.type == "tool_use"
                    ):
                        block = event.content_block
                        headers[event.index] = ToolCall(
                            block.id, block.name, json.dumps(block.input)
                        )
                    if (
                        event.type == "content_block_delta"
                        and event.delta.type == "input_json_delta"
                    ):
                        fragments.setdefault(event.index, []).append(
                            event.delta.partial_json
                        )
                    if event.type == "message_start":
                        _capture_usage(call, usage_counts, event.message.usage)
                    elif event.type == "message_delta":
                        final_output_received = _capture_usage(
                            call, usage_counts, event.usage
                        )
                    elif event.type == "message_stop" and call is not None:
                        call.add_usage(None, None, complete=final_output_received)
                    if (
                        event.type == "content_block_delta"
                        and event.delta.type == "text_delta"
                        and event.delta.text
                    ):
                        if call is not None:
                            call.on_text()
                        yield StreamEvent(text=event.delta.text)
                if stopped:
                    final = await response.get_final_message()
                    finish_reason = final.stop_reason
                    if adaptive:
                        replay = _capture_reasoning(
                            self._reasoning_source, final.content
                        )
                    if finish_reason == "tool_use":
                        headers = {
                            index: ToolCall(
                                block.id, block.name, json.dumps(block.input)
                            )
                            for index, block in enumerate(final.content)
                            if block.type == "tool_use"
                        }
            calls = [
                ToolCall(
                    header.id,
                    header.name,
                    "".join(fragments[index]) if index in fragments else header.input,
                )
                for index, header in sorted(headers.items())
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
            if stopped and isinstance(finish_reason, str):
                status = "success"
            else:
                failure = ProviderError("protocol")
        finally:
            tool_batch_complete = finish_reason == "tool_use"
            if call is not None:
                invalid_tools = status == "success" and malformed_tool_batch(
                    calls, finish_reason, complete=tool_batch_complete
                )
                call.record_tool_calls(
                    calls or (header for _, header in sorted(headers.items())),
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
            input_total = _input_total(usage_counts)
            if input_total is not None and final_output_received:
                yield StreamEvent(
                    usage=Usage(
                        input_total,
                        usage_counts["output_tokens"],
                        cache_write=usage_counts.get("cache_creation_input_tokens", 0),
                        cache_read=usage_counts.get("cache_read_input_tokens", 0),
                        input_includes_cache=True,
                        cache_read_reported="cache_read_input_tokens" in usage_counts,
                    )
                )
            yield StreamEvent(
                done=True,
                tool_calls=calls,
                finish_reason=finish_reason,
                tool_batch_complete=tool_batch_complete,
                reasoning_replay=replay,
            )
        else:
            yield StreamEvent(err=failure)

    async def aclose(self) -> None:
        await self._client.close()
