from math import ceil

from ..llm import Message, Usage
from .const import ESTIMATE_CHARS_PER_TOKEN


def usage_anchor(usage: Usage) -> int:
    cached = 0 if usage.input_includes_cache else usage.cache_read + usage.cache_write
    return usage.input_tokens + cached + usage.output_tokens


def message_chars(messages: list[Message]) -> int:
    return sum(
        len(message.content.encode("utf-8"))
        + sum(len(call.input.encode("utf-8")) for call in message.tool_calls)
        + sum(len(result.content.encode("utf-8")) for result in message.tool_results)
        for message in messages
    )


def estimate_tokens(anchor: int, messages: list[Message], anchor_msg_len: int) -> int:
    recent = messages[max(0, anchor_msg_len) :]
    return anchor + ceil(message_chars(recent) / ESTIMATE_CHARS_PER_TOKEN)


def remaining_message_bytes(messages: list[Message], token_limit: int) -> int:
    # The rounded estimate must be strictly below the limit.
    chars, tokens = ESTIMATE_CHARS_PER_TOKEN.as_integer_ratio()
    max_bytes = (token_limit - 1) * chars // tokens
    return max_bytes - message_chars(messages)
