"""Serial background extraction across the active and previously opened sessions."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..llm import Provider
from ..memory import TurnSnapshot
from ..session import Record, SessionWriter, load_session

if TYPE_CHECKING:
    from .runtime import SessionRuntime

logger = logging.getLogger(__name__)


@dataclass
class _Job:
    runtime: SessionRuntime
    provider: Provider
    turns: tuple[TurnSnapshot, ...]
    explicit: bool


class ExtractionScheduler:
    def __init__(self) -> None:
        self.active: SessionRuntime | None = None
        self._pending: deque[_Job] = deque()
        self._current: _Job | None = None
        self._worker: asyncio.Task | None = None
        self._operation: asyncio.Task | None = None

    def activate(self, runtime: SessionRuntime) -> None:
        self.active = runtime

    @property
    def has_explicit(self) -> bool:
        return bool(self._current and self._current.explicit) or any(
            job.explicit for job in self._pending
        )

    def schedule(
        self, runtime: SessionRuntime, provider: Provider, explicit_id: str | None
    ) -> None:
        # Queued jobs retain their provider and turns, including during an in-flight
        # failure. A later trigger may retry after that job has actually finished.
        jobs = [job for job in self._pending if job.runtime.session == runtime.session]
        if self._current and self._current.runtime.session == runtime.session:
            jobs.append(self._current)
        assigned = {turn.turn_id for job in jobs for turn in job.turns}
        available = (
            t for t in runtime.pending_turns.values() if t.turn_id not in assigned
        )
        if explicit_id is not None:
            # Give this turn the first slot even if the model can accept only one.
            explicit = runtime.pending_turns[explicit_id]
            turns = (explicit, *(t for t in available if t.turn_id != explicit_id))
            self._pending.append(_Job(runtime, provider, turns, explicit=True))
        else:
            turns = tuple(available)
            if not turns:
                return
            for job in self._pending:
                if (
                    not job.explicit
                    and job.runtime.session == runtime.session
                    and job.provider is provider
                ):
                    job.turns += turns
                    break
            else:
                self._pending.append(_Job(runtime, provider, turns, explicit=False))
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._work())

    async def _work(self) -> None:
        while self._pending:
            job = self._pending.popleft()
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

        async def commit(ids, apply):
            record = Record(
                "memory_processed",
                processed_turn_ids=tuple(t.turn_id for t in turns if t.turn_id in ids),
            )
            active = self.active
            if active and active.session == owner.session:
                async with active.archive_guard:
                    if self.active is active:
                        if not ids.issubset(active.pending_turns):
                            return False
                        await apply()
                        return active.writer is None or await active.archive(record)
            return await _commit_detached(owner, record, apply)

        ids = await owner.memory.extract(
            job.provider, owner.context_window, turns, commit=commit
        )
        if not ids:
            return
        for runtime in (owner, self.active):
            if runtime and runtime.session == owner.session:
                for turn_id in ids:
                    runtime.pending_turns.pop(turn_id, None)

    async def drain(self) -> None:
        if self._worker is not None:
            await asyncio.shield(self._worker)

    async def discard_turns(self, runtime: SessionRuntime, surviving: set[str]) -> None:
        retained = deque()
        for job in self._pending:
            if job.runtime.session == runtime.session:
                job.turns = tuple(
                    turn for turn in job.turns if turn.turn_id in surviving
                )
            if job.turns:
                retained.append(job)
        self._pending = retained
        running, operation = self._current, self._operation
        if (
            running is not None
            and operation is not None
            and running.runtime.session == runtime.session
        ):
            turns = tuple(turn for turn in running.turns if turn.turn_id in surviving)
            if len(turns) != len(running.turns):
                if turns:
                    self._pending.appendleft(
                        _Job(running.runtime, running.provider, turns, running.explicit)
                    )
                operation.cancel()
                await asyncio.gather(operation, return_exceptions=True)

    async def shutdown(self, timeout: float = 8.0) -> None:
        self._pending = deque(job for job in self._pending if job.explicit)
        if self._operation and self._current and not self._current.explicit:
            self._operation.cancel()
        if self._worker is None:
            return
        try:
            await asyncio.wait_for(self.drain(), timeout)
        except TimeoutError:
            self._pending.clear()
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)


async def _commit_detached(runtime: SessionRuntime, record: Record, apply) -> bool:
    try:
        writer = SessionWriter.open(runtime.session, existing_only=True)
    except FileNotFoundError:
        return False
    if writer is None:
        return False
    try:
        current = await asyncio.to_thread(load_session, runtime.session)
        eligible = {
            turn.turn_id for turn in current.successful_turns
        } - current.processed_turn_ids
        if not eligible.issuperset(record.processed_turn_ids):
            return False
        await apply()
        await writer.append_async(record)
    finally:
        await writer.aclose()
    return True
