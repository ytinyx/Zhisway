from math import ceil

from ..llm import Message, System, ToolDefinition, Usage
from .const import ESTIMATE_CHARS_PER_TOKEN
from .recovery import render_tools_block


def usage_anchor(usage: Usage) -> int:
    cached = 0 if usage.input_includes_cache else usage.cache_read + usage.cache_write
    return usage.input_tokens + cached + usage.output_tokens


def message_chars(messages: list[Message]) -> int:
    return sum(
        len(message.content.encode("utf-8"))
        + sum(len(call.input.encode("utf-8")) for call in message.tool_calls)
        + sum(len(result.content.encode("utf-8")) for result in message.tool_results)
        + (
            sum(
                len(value.encode("utf-8"))
                for value in message.reasoning_replay.content_values()
            )
            if message.reasoning_replay is not None
            else 0
        )
        for message in messages
    )


def request_overhead_bytes(
    system: System, tools: list[ToolDefinition], reminder: str
) -> int:
    surrounding = system.stable + system.environment + reminder
    if tools:
        surrounding += render_tools_block(tools)
    return len(surrounding.encode("utf-8"))


def estimate_tokens(
    anchor: int, messages: list[Message], anchor_msg_len: int, *, extra_bytes: int = 0
) -> int:
    recent = messages[max(0, anchor_msg_len) :]
    additional = message_chars(recent) + extra_bytes
    return max(0, anchor + ceil(additional / ESTIMATE_CHARS_PER_TOKEN))


def remaining_message_bytes(messages: list[Message], token_limit: int) -> int:
    # The rounded estimate must be strictly below the limit.
    chars, tokens = ESTIMATE_CHARS_PER_TOKEN.as_integer_ratio()
    max_bytes = (token_limit - 1) * chars // tokens
    return max_bytes - message_chars(messages)
