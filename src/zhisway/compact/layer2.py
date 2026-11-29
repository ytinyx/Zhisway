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
    SummaryMessage,
    build_summary_prompt,
    extract_summary,
    restore_user_section,
)
from .token import estimate_tokens, message_chars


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
    request = Request(messages=build_summary_prompt(messages))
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
) -> list[Message]:
    files = recovery.snapshot()
    summary = await ptl_retry(provider, messages, context_window)
    prior = (
        messages[0] if messages and isinstance(messages[0], SummaryMessage) else None
    )
    history = messages[1 + prior.has_bridge :] if prior is not None else messages
    earlier = prior.omitted_user_messages if prior is not None else ()
    originals = earlier + tuple(msg.content for msg in history if msg.role == "user")
    summary = restore_user_section(summary, originals)
    if summary is None:
        raise CompactError("模型摘要缺少完整的九个小节")

    recent = pick_recent_tail(history)
    replaced = history[: len(history) - len(recent)]
    omitted = earlier + tuple(msg.content for msg in replaced if msg.role == "user")
    attachment = build_recovery_attachment(files, tools)
    has_bridge = bool(recent and recent[0].role == "user")
    recovered: list[Message] = [
        SummaryMessage(
            "user",
            f"## 历史会话摘要\n{summary}\n\n{attachment}",
            omitted_user_messages=omitted,
            has_bridge=has_bridge,
        )
    ]
    if has_bridge:
        recovered.append(Message("assistant", "已加载上下文摘要与恢复信息。"))
    return recovered + recent
