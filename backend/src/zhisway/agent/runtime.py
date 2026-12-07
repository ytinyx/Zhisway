import asyncio
import re
from dataclasses import dataclass, field

from ..compact.state import (
    AutoCompactTrackingState,
    ContentReplacementState,
    RecoveryState,
    SessionContext,
)
from ..compact.token import usage_anchor
from ..hooks.engine import HookState
from ..llm import Provider, ToolCall, Usage
from ..memory import MemoryManager, TurnSnapshot
from ..permission.sandbox import project_target
from ..session import LoadedSession, Record, SessionWriter
from ..skills import ActiveSkills
from ..subagent.tasks import TaskManager
from .extraction import ExtractionScheduler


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
    archive_guard: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    anchor_overhead_bytes: int | None = field(default=None, init=False)
    _tool_ids: set[str] = field(default_factory=set, init=False, repr=False)

    writer: SessionWriter | None = None
    active_skills: ActiveSkills = field(default_factory=ActiveSkills)
    hook_state: HookState = field(default_factory=HookState, repr=False)
    tasks: TaskManager = field(default_factory=TaskManager, repr=False)
    mutation_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    instructions: str = ""
    memory: MemoryManager | None = None
    scheduler: ExtractionScheduler = field(
        default_factory=ExtractionScheduler, repr=False
    )
    restore_reminder: str = ""
    success_count: int = field(default=0, init=False)
    pending_turns: dict[str, TurnSnapshot] = field(
        default_factory=dict, init=False, repr=False
    )
    has_real_user: bool = field(default=False, init=False)
    archive_notice: str = field(default="", init=False)
    rewind_notice_pending: bool = field(default=True, init=False)
    applied_rewinds: set[str] = field(default_factory=set, init=False)
    rewind_pending: bool = field(default=False, init=False)
    file_head: str = field(default="", init=False)
    _archive_failed: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        if self.scheduler.active is None:
            self.scheduler.activate(self)

    def restore_state(self, loaded: LoadedSession) -> None:
        self.active_skills = ActiveSkills()
        self._tool_ids.update(loaded.tool_ids)
        self.has_real_user = loaded.has_real_user
        self.applied_rewinds.update(loaded.committed_rewinds)
        self.success_count = len(loaded.successful_turns)
        self.pending_turns = {
            t.turn_id: TurnSnapshot(t.turn_id, t.user, t.assistant)
            for t in loaded.successful_turns
            if t.turn_id not in loaded.processed_turn_ids
        }
        self.reset_anchor()

    @property
    def saved(self) -> bool:
        return self.writer is not None and not self._archive_failed

    async def archive(self, record: Record, *, required: bool = True) -> bool:
        if self.writer is None or self._archive_failed:
            return False
        try:
            if required:
                await self.writer.append_async(record)
            else:
                await self.writer.append_optional_async(record)
        except (OSError, ValueError):
            if required:
                self._archive_failed = True
                self.archive_notice = "会话存档不可用，本次对话将继续保存在内存中。"
            return False
        return True

    async def close_writer(self) -> None:
        async with self.archive_guard:
            writer, self.writer = self.writer, None
            if writer is not None:
                await writer.aclose()

    def record_success(self, provider: Provider, turn: TurnSnapshot) -> None:
        self.success_count += 1
        if self.memory is None:
            return
        self.pending_turns[turn.turn_id] = turn
        explicit = bool(
            re.search(
                r"记住|记忆|别忘|\b(?:remember|memo)\b",
                turn.user,
                re.IGNORECASE | re.ASCII,
            )
        )
        if explicit or self.success_count % 5 == 0:
            self.scheduler.schedule(self, provider, turn.turn_id if explicit else None)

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
        if self.session.checkout_id:
            archived = project_target(self.session.work_dir, path)
            if (
                archived is not None
                and (self.session.work_dir / archived).parent == self.session.spill_dir
            ):
                with self.replacement.lock:
                    if (
                        self.session.work_dir / archived
                    ).name in self.replacement.replacements:
                        self.replacement.seen_ids.add(tool_id)
                return
        resolved = project_target(self.session.operation_root, path)
        if resolved is None:
            return
        target = self.session.operation_root / resolved
        if target.parent == self.session.spill_dir:
            with self.replacement.lock:
                if target.name in self.replacement.replacements:
                    self.replacement.seen_ids.add(tool_id)
            return
        self.recovery.record_file(resolved, content, start_line=start_line)
