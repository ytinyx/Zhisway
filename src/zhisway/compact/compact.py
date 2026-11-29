import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from enum import Enum

from ..llm import Message, Provider, ProviderError, ToolDefinition
from .const import automatic_threshold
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


@dataclass(frozen=True)
class CompactEvent:
    trigger: TriggerKind
    before_tokens: int
    after_tokens: int | None = None
    error: str = ""


@dataclass
class ManageOutput:
    messages: list[Message]
    before_tokens: int
    after_tokens: int
    compacted: bool = False
    event: CompactEvent | None = None


async def manage_context(
    inputs: ManageInput, trigger: TriggerKind
) -> AsyncGenerator[CompactEvent | ManageOutput, None]:
    messages = inputs.messages
    if trigger is not TriggerKind.MANUAL:
        messages = await asyncio.to_thread(
            offload_and_snip, messages, inputs.replacement, inputs.session
        )
    before = estimate_tokens(inputs.anchor, messages, inputs.anchor_len)
    automatic = trigger is TriggerKind.AUTO
    threshold = automatic_threshold(inputs.context_window)
    if automatic and (
        threshold <= 0 or before < threshold or inputs.tracking.tripped()
    ):
        yield ManageOutput(messages, before, before)
        return

    yield CompactEvent(trigger, before)
    try:
        compacted = await run_summary(
            inputs.provider,
            messages,
            inputs.context_window,
            inputs.tool_defs,
            inputs.recovery,
        )
    except Exception as error:  # noqa: BLE001
        if automatic:
            inputs.tracking.record_failure()
        hint = (
            str(error)
            if isinstance(error, (CompactError, ProviderError))
            else "模型摘要失败"
        )
        yield ManageOutput(
            messages, before, before, event=CompactEvent(trigger, before, error=hint)
        )
        return

    if automatic:
        inputs.tracking.record_success()
    after = estimate_tokens(0, compacted, 0)
    yield ManageOutput(
        compacted,
        before,
        after,
        compacted=True,
        event=CompactEvent(trigger, before, after),
    )
