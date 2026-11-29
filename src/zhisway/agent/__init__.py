import json
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass
from enum import Enum
from typing import Any

from ..conversation import Conversation
from ..llm import (
    Provider,
    ProviderError,
    StreamEvent,
    ToolCall,
    ToolResult,
    mask_credentials,
)
from ..tool import Registry, Result, parse_arguments

_CALL_ENDINGS = {"tool_use", "tool_calls", "stop"}


class Phase(Enum):
    START = "start"
    END = "end"


@dataclass
class ToolEvent:
    phase: Phase
    name: str
    args_preview: str
    result: Result | None = None


@dataclass
class Event:
    text: str = ""
    tool: ToolEvent | None = None
    done: bool = False
    err: Exception | None = None


class Agent:
    def __init__(
        self, provider: Provider, registry: Registry, *, secrets: tuple[str, ...] = ()
    ) -> None:
        self._provider = provider
        self._registry = registry
        self._secrets = secrets

    async def run(
        self, conv: Conversation, question: str
    ) -> AsyncGenerator[Event, None]:
        history = conv.messages()
        staged = Conversation()
        staged.add_user(question)
        definitions = self._registry.definitions()

        for attempt in range(2):
            pieces: list[str] = []
            calls: list[ToolCall] = []
            terminal: StreamEvent | None = None
            try:
                messages = history + staged.messages()
                stream = (
                    self._provider.stream(messages, definitions)
                    if definitions
                    else self._provider.stream(messages)
                )
                async with aclosing(stream) as events:
                    async for event in events:
                        if event.text:
                            pieces.append(event.text)
                            yield Event(text=event.text)
                        calls.extend(event.tool_calls)
                        if event.err is not None or event.done:
                            terminal = event
                            break
            except Exception:  # noqa: BLE001
                yield Event(err=ProviderError("request"))
                return
            if terminal is None or terminal.err is not None:
                error = terminal.err if terminal is not None else None
                yield Event(
                    err=error
                    if isinstance(error, ProviderError)
                    else ProviderError("request")
                )
                return

            text = "".join(pieces)
            if attempt or not calls:
                if not attempt and terminal.finish_reason in ("tool_calls", "tool_use"):
                    yield Event(err=ProviderError("protocol"))
                    return
                if not text.strip():
                    if not attempt:
                        yield Event(text="模型未返回正文")
                        yield Event(done=True)
                        return
                    text = "本轮工具已执行，可以继续提问"
                    yield Event(text=text)
                staged.add_assistant(text)
                conv.commit_turn(staged.messages())
                yield Event(done=True)
                return

            if terminal.tool_batch_complete is False or not _complete_batch(
                calls, terminal.finish_reason
            ):
                yield Event(err=ProviderError("protocol"))
                return
            replays = []
            results = []
            for call in calls:
                shown_name = mask_credentials(call.name, self._secrets)
                args_preview, replay = self._prepare_call(call)
                yield Event(tool=ToolEvent(Phase.START, shown_name, args_preview))
                result = await self._registry.execute(call.name, call.input)
                content = mask_credentials(result.content, self._secrets)
                results.append(ToolResult(call.id, content, result.is_error))
                replays.append(replay)
                yield Event(
                    tool=ToolEvent(
                        Phase.END,
                        shown_name,
                        args_preview,
                        Result(content, result.is_error, result.exit_code),
                    )
                )
            staged.add_assistant_with_tool_calls(text, replays)
            staged.add_tool_results(results)

    def _prepare_call(self, call: ToolCall) -> tuple[str, ToolCall]:
        try:
            values = parse_arguments(call.input)
        except (TypeError, ValueError):
            values = {}
        safe_values = _mask_arguments(values, self._secrets)
        preview = " · ".join(
            str(safe_values[key])
            for key in ("path", "command", "pattern", "glob")
            if key in safe_values
        )
        if len(preview) > 80:
            preview = preview[:79] + "…"
        name = mask_credentials(call.name, self._secrets)
        if name != call.name:
            name = "redacted_tool"
        return preview, ToolCall(
            call.id, name, json.dumps(safe_values, ensure_ascii=False)
        )


def _mask_arguments(value: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(value, dict):
        return {
            mask_credentials(key, secrets): _mask_arguments(child, secrets)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [_mask_arguments(child, secrets) for child in value]
    if isinstance(value, str):
        return mask_credentials(value, secrets)
    return value


def _complete_batch(calls: list[ToolCall], reason: str | None) -> bool:
    return (
        reason in _CALL_ENDINGS
        and all(
            isinstance(call.id, str)
            and call.id.strip()
            and isinstance(call.name, str)
            and call.name.strip()
            for call in calls
        )
        and len({call.id for call in calls}) == len(calls)
    )
