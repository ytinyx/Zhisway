"""Serial background extraction across the active and previously opened sessions."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..llm import Provider
from ..memory import TurnSnapshot
from ..session import Record, SessionContext, SessionWriter

if TYPE_CHECKING:
    from .runtime import SessionRuntime

logger = logging.getLogger(__name__)


@dataclass
class _Job:
    runtime: SessionRuntime
    provider: Provider
    turns: tuple[TurnSnapshot, ...]
    explicit_ids: set[str]


class ExtractionScheduler:
    def __init__(self) -> None:
        self.active: SessionRuntime | None = None
        self._pending: dict[tuple[SessionContext, int], _Job] = {}
        self._current: _Job | None = None
        self._worker: asyncio.Task | None = None
        self._operation: asyncio.Task | None = None

    def activate(self, runtime: SessionRuntime) -> None:
        self.active = runtime

    @property
    def has_explicit(self) -> bool:
        return bool(self._current and self._current.explicit_ids) or any(
            job.explicit_ids for job in self._pending.values()
        )

    def schedule(
        self, runtime: SessionRuntime, provider: Provider, explicit_id: str | None
    ) -> None:
        key = (runtime.session, id(provider))
        previous = self._pending.get(key)
        explicit_ids = set(previous.explicit_ids) if previous else set()
        if explicit_id:
            explicit_ids.add(explicit_id)
        # The calling session owns these immutable turns even after another session opens.
        turns = tuple(
            sorted(
                runtime.pending_turns.values(),
                key=lambda turn: turn.turn_id not in explicit_ids,
            )
        )
        self._pending[key] = _Job(runtime, provider, turns, explicit_ids)
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._work())

    async def _work(self) -> None:
        while self._pending:
            key = next(iter(self._pending))
            job = self._pending.pop(key)
            self._current = job
            self._operation = asyncio.create_task(self._run(job))
            try:
                await self._operation
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("记忆提取未完成（%s）", type(exc).__name__)
            finally:
                self._current = None
                self._operation = None

    async def _run(self, job: _Job) -> None:
        owner = job.runtime
        active = self.active
        source = active if active and active.session == owner.session else owner
        turns = tuple(t for t in job.turns if t.turn_id in source.pending_turns)
        if not turns or owner.memory is None:
            return
        ids = await owner.memory.extract(job.provider, owner.context_window, turns)
        if not ids:
            return
        record = Record(
            "memory_processed",
            processed_turn_ids=tuple(t.turn_id for t in turns if t.turn_id in ids),
        )
        active = self.active
        if active and active.session == owner.session:
            if not await active.archive(record):
                return
        else:
            write = asyncio.create_task(_append_detached(owner, record))
            try:
                stored = await asyncio.shield(write)
            except asyncio.CancelledError:
                await asyncio.gather(write, return_exceptions=True)
                raise
            if not stored:
                return
        for runtime in (owner, self.active):
            if runtime and runtime.session == owner.session:
                for turn_id in ids:
                    runtime.pending_turns.pop(turn_id, None)

    async def drain(self) -> None:
        if self._worker is not None:
            await asyncio.shield(self._worker)

    async def shutdown(self, timeout: float = 8.0) -> None:
        self._pending = {k: j for k, j in self._pending.items() if j.explicit_ids}
        if self._operation and self._current and not self._current.explicit_ids:
            self._operation.cancel()
        if self._worker is None:
            return
        try:
            await asyncio.wait_for(self.drain(), timeout)
        except TimeoutError:
            self._pending.clear()
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)


async def _append_detached(runtime: SessionRuntime, record: Record) -> bool:
    # Acquire without waiting for another terminal and never recreate a missing archive.
    writer = await asyncio.to_thread(
        SessionWriter.open, runtime.session, existing_only=True
    )
    if writer is None:
        return False
    try:
        await writer.append_async(record)
    finally:
        await writer.aclose()
    return True
