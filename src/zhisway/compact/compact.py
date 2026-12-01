import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from enum import Enum

from ..llm import Message, Provider, ProviderError, ToolDefinition
from .const import MANUAL_SAFETY_MARGIN, automatic_threshold
from .layer1 import offload_and_snip
from .layer2 import CompactError, run_summary
from .state import (
    AutoCompactTrackingState,
    ContentReplacementState,
    RecoveryState,
    SessionContext,
)
from .token import estimate_tokens


class TriggerKind(Enum):
    AUTO = "auto"
    MANUAL = "manual"
    EMERGENCY = "emergency"


@dataclass
class ManageInput:
    provider: Provider
    messages: list[Message]
    tool_defs: list[ToolDefinition]
    session: SessionContext
    replacement: ContentReplacementState
    recovery: RecoveryState
    tracking: AutoCompactTrackingState
    context_window: int = 200_000
    anchor: int = 0
    anchor_len: int = 0
    request_overhead_bytes: int = 0
    anchor_overhead_bytes: int | None = None


@dataclass(frozen=True)
class CompactEvent:
    trigger: TriggerKind
    before_tokens: int
    after_tokens: int | None = None
    error: str = ""
    replaced_tool_results: int = 0


@dataclass
class ManageOutput:
    messages: list[Message]
    before_tokens: int
    after_tokens: int
    compacted: bool = False
    event: CompactEvent | None = None
    anchor_invalidated: bool = False


async def manage_context(
    inputs: ManageInput, trigger: TriggerKind
) -> AsyncGenerator[CompactEvent | ManageOutput, None]:
    messages = inputs.messages
    changed_at: list[int] = []
    if trigger is not TriggerKind.MANUAL:
        messages = await asyncio.to_thread(
            offload_and_snip, messages, inputs.replacement, inputs.session
        )
        changed_at = [
            index
            for index, (old, new) in enumerate(
                zip(inputs.messages, messages, strict=True)
            )
            for original, replacement in zip(
                old.tool_results, new.tool_results, strict=True
            )
            if original.content != replacement.content
        ]
    anchor_invalidated = any(index < inputs.anchor_len for index in changed_at)
    anchor, anchor_len = (
        (0, 0) if anchor_invalidated else (inputs.anchor, inputs.anchor_len)
    )
    extra_bytes = inputs.request_overhead_bytes
    if anchor or anchor_len:
        observed = inputs.anchor_overhead_bytes
        extra_bytes = extra_bytes - observed if observed is not None else 0
    before = estimate_tokens(anchor, messages, anchor_len, extra_bytes=extra_bytes)
    replaced_count = len(changed_at)
    automatic = trigger is TriggerKind.AUTO
    threshold = automatic_threshold(inputs.context_window)
    if automatic and (
        threshold <= 0 or before < threshold or inputs.tracking.tripped()
    ):
        yield ManageOutput(
            messages, before, before, anchor_invalidated=anchor_invalidated
        )
        return

    yield CompactEvent(trigger, before, replaced_tool_results=replaced_count)
    limit = inputs.context_window
    if trigger is TriggerKind.EMERGENCY:
        limit -= MANUAL_SAFETY_MARGIN
    try:
        compacted = await run_summary(
            inputs.provider,
            messages,
            inputs.context_window,
            inputs.tool_defs,
            inputs.recovery,
            result_limit=limit,
            request_overhead_bytes=inputs.request_overhead_bytes,
        )
        after = estimate_tokens(
            0, compacted, 0, extra_bytes=inputs.request_overhead_bytes
        )
        if after >= limit:
            raise CompactError("摘要后的历史仍超出可用上下文窗口")
    except Exception as error:  # noqa: BLE001
        if automatic:
            inputs.tracking.record_failure()
        hint = (
            str(error)
            if isinstance(error, (CompactError, ProviderError))
            else "模型摘要失败"
        )
        yield ManageOutput(
            messages,
            before,
            before,
            event=CompactEvent(
                trigger, before, error=hint, replaced_tool_results=replaced_count
            ),
            anchor_invalidated=anchor_invalidated,
        )
        return

    if automatic:
        inputs.tracking.record_success()
    yield ManageOutput(
        compacted,
        before,
        after,
        compacted=True,
        event=CompactEvent(
            trigger, before, after, replaced_tool_results=replaced_count
        ),
        anchor_invalidated=anchor_invalidated,
    )
