from contextlib import aclosing
from itertools import chain
from math import ceil

from ..llm import (
    ROLE_TOOL,
    Message,
    PromptTooLongError,
    Provider,
    Request,
    ToolDefinition,
)
from .const import (
    ESTIMATE_CHARS_PER_TOKEN,
    KEEP_RECENT_TOKENS,
    MIN_KEEP_MESSAGES,
    PTL_DROP_PROPORTION,
    PTL_RETRY_LIMIT,
    summary_input_threshold,
)
from .recovery import build_recovery_attachment
from .state import RecoveryState
from .summary_prompt import (
    SUMMARY_BRIDGE_TEXT,
    SummaryMessage,
    build_summary_prompt,
    extract_summary,
    restore_user_section,
)
from .token import estimate_tokens, message_chars, remaining_message_bytes


class CompactError(Exception):
    pass


def pick_recent_tail(messages: list[Message]) -> list[Message]:
    size = 0
    start = len(messages)
    for index in range(len(messages) - 1, -1, -1):
        start = index
        size += message_chars([messages[index]])
        if (
            ceil(size / ESTIMATE_CHARS_PER_TOKEN) >= KEEP_RECENT_TOKENS
            and len(messages) - start >= MIN_KEEP_MESSAGES
        ):
            break
    if start and start < len(messages) and messages[start].role == ROLE_TOOL:
        previous = messages[start - 1]
        if previous.role == "assistant" and previous.tool_calls:
            start -= 1
    return messages[start:]


def group_by_user_turn(messages: list[Message]) -> list[list[Message]]:
    groups: list[list[Message]] = []
    for message in messages:
        if not groups or message.role == "user":
            groups.append([])
        groups[-1].append(message)
    return groups


async def summarize_once(
    provider: Provider, messages: list[Message], context_window: int
) -> str:
    request = Request(messages=build_summary_prompt(messages), purpose="compact")
    if estimate_tokens(0, request.messages, 0) > summary_input_threshold(
        context_window
    ):
        raise PromptTooLongError
    pieces: list[str] = []
    async with aclosing(provider.stream(request)) as stream:
        async for event in stream:
            if event.err is not None:
                raise event.err
            if event.text:
                pieces.append(event.text)
            if event.done:
                summary = extract_summary("".join(pieces))
                if summary:
                    return summary
                break
    raise CompactError("模型没有返回完整的摘要正文")


async def ptl_retry(
    provider: Provider, messages: list[Message], context_window: int
) -> str:
    groups = group_by_user_turn(messages)
    retries = 0
    while groups:
        try:
            return await summarize_once(
                provider, list(chain.from_iterable(groups)), context_window
            )
        except PromptTooLongError:
            drop = (
                1
                if retries < PTL_RETRY_LIMIT
                else ceil(len(groups) * PTL_DROP_PROPORTION)
            )
            groups = groups[drop:]
            retries += 1
    raise CompactError("没有可摘要的历史，或历史超过了摘要预算")


async def run_summary(
    provider: Provider,
    messages: list[Message],
    context_window: int,
    tools: list[ToolDefinition],
    recovery: RecoveryState,
    *,
    result_limit: int,
    request_overhead_bytes: int = 0,
) -> list[Message]:
    files = recovery.snapshot()
    prior = (
        messages[0] if messages and isinstance(messages[0], SummaryMessage) else None
    )
    history_start = 1 + prior.has_bridge if prior is not None else 0
    history = messages[history_start:]
    recent = pick_recent_tail(history)
    prefix_end = len(messages) - len(recent)
    replaced = messages[history_start:prefix_end]
    # Short histories still supply context for an explicitly requested summary.
    source = replaced or history
    if prior is not None:
        source = [Message("user", prior.content[: prior.summary_end]), *replaced]
    summary = await ptl_retry(provider, source, context_window)

    earlier = prior.omitted_user_messages if prior is not None else ()
    originals = earlier + tuple(msg.content for msg in history if msg.role == "user")
    summary = restore_user_section(summary, originals)
    if summary is None:
        raise CompactError("模型摘要缺少完整的九个小节")

    omitted = earlier + tuple(msg.content for msg in replaced if msg.role == "user")
    summary_content = f"## 历史会话摘要\n{summary}"
    has_bridge = bool(recent and recent[0].role == "user")
    summary_message = SummaryMessage(
        "user",
        summary_content,
        omitted_user_messages=omitted,
        has_bridge=has_bridge,
        summary_end=len(summary_content),
    )
    recovered: list[Message] = [summary_message]
    if has_bridge:
        recovered.append(Message("assistant", SUMMARY_BRIDGE_TEXT))
    recovered.extend(recent)
    budget = remaining_message_bytes(recovered, result_limit) - request_overhead_bytes
    attachment = build_recovery_attachment(files, tools, budget - 2)
    if attachment:
        summary_message.content += f"\n\n{attachment}"
    return recovered
