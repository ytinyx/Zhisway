import asyncio
from dataclasses import dataclass, field

from ..compact.state import (
    AutoCompactTrackingState,
    ContentReplacementState,
    RecoveryState,
    SessionContext,
)
from ..compact.token import usage_anchor
from ..llm import ToolCall, Usage
from ..permission.sandbox import project_target


@dataclass
class SessionRuntime:
    session: SessionContext
    context_window: int
    replacement: ContentReplacementState = field(
        default_factory=ContentReplacementState
    )
    recovery: RecoveryState = field(default_factory=RecoveryState)
    tracking: AutoCompactTrackingState = field(default_factory=AutoCompactTrackingState)
    anchor: int = 0
    anchor_len: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    anchor_overhead_bytes: int | None = field(default=None, init=False)
    _tool_ids: set[str] = field(default_factory=set, init=False, repr=False)

    def observe_usage(
        self, usage: Usage, message_count: int, *, overhead_bytes: int | None = None
    ) -> None:
        self.anchor = usage_anchor(usage)
        self.anchor_len = message_count
        self.anchor_overhead_bytes = overhead_bytes

    def reset_anchor(self) -> None:
        self.anchor = 0
        self.anchor_len = 0
        self.anchor_overhead_bytes = None

    def reserve_tool_ids(self, calls: list[ToolCall]) -> bool:
        ids = {call.id for call in calls}
        with self.replacement.lock:
            if ids & self._tool_ids or ids & self.replacement.seen_ids:
                return False
            self._tool_ids.update(ids)
            return True

    def record_read(
        self, tool_id: str, path: str, content: str, *, start_line: int = 1
    ) -> None:
        if start_line > 1 and not content:
            return
        resolved = project_target(self.session.work_dir, path)
        if resolved is None:
            return
        target = self.session.work_dir / resolved
        if target.parent == self.session.spill_dir:
            with self.replacement.lock:
                if target.name in self.replacement.replacements:
                    self.replacement.seen_ids.add(tool_id)
            return
        self.recovery.record_file(resolved, content, start_line=start_line)
