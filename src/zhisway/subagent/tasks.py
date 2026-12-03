from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import TYPE_CHECKING
from uuid import uuid4

from ..worktree.task import worktree_message
from .notifications import TaskNoticeQueue

if TYPE_CHECKING:
    from ..agent.event import ApprovalRequest

Worker = Callable[["TaskRun", str], Awaitable[str]]
MAX_RUNNING = 4
MAX_RETAINED = 64
AUTO_BACKGROUND_SECONDS = 120


@dataclass(eq=False, slots=True)
class TaskRun:
    id: str
    label: str
    worker: Worker = field(repr=False)
    name: str = ""
    owner: str = ""
    background: bool = False
    cancel_with_parent: bool = True
    origin: str = "user"
    readonly: bool = False
    cleanup: Callable[[], None] | None = field(default=None, repr=False)
    finish_round: Callable[[TaskRun], Awaitable[None]] | None = field(
        default=None, repr=False
    )
    workspace: dict | None = None
    started: bool = field(default=False, repr=False)
    settling: bool = field(default=False, repr=False)
    parent_cancel: asyncio.Event | None = field(default=None, repr=False)
    round: int = 1
    status: str = "running"
    result: str = ""
    error: str = ""
    start: float = field(default_factory=monotonic)
    end: float | None = None
    tool_count: int = 0
    last_activity: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    approval: ApprovalRequest | None = field(default=None, repr=False)
    cancel: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    activity: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    handoff: asyncio.Future[str] = field(init=False, repr=False)
    job: asyncio.Task[str] = field(init=False, repr=False)

    def summary(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.label,
            "status": self.status,
            "round": self.round,
            "tool_count": self.tool_count,
            "last_activity": self.last_activity,
            **({"worktree": self.workspace} if self.workspace is not None else {}),
        }

    def detail(self) -> dict:
        return {
            **self.summary(),
            "result": self.result,
            "error": self.error,
            "elapsed_seconds": round((self.end or monotonic()) - self.start, 3),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
        }


class TaskManager:
    def __init__(self, *, enabled: bool = True) -> None:
        self.enabled = enabled
        self.notices = TaskNoticeQueue()
        self._tasks: dict[str, TaskRun] = {}
        self._finished: dict[str, None] = {}
        self.closed = False
        self.other_running: Callable[[], int] = lambda: 0
        self.capacity_available: Callable[[], None] = lambda: None

    @property
    def running(self) -> int:
        return sum(task.status == "running" for task in self._tasks.values())

    def _accept(self) -> None:
        if self.closed:
            raise ValueError("当前会话已进入收尾")
        if self.running + self.other_running() >= MAX_RUNNING:
            raise ValueError(f"当前会话最多同时运行 {MAX_RUNNING} 个子任务")

    def start(
        self,
        label: str,
        worker: Worker,
        prompt: str,
        *,
        name: str = "",
        owner: str = "",
        background: bool = False,
        origin: str = "user",
        readonly: bool = False,
        cleanup: Callable[[], None] | None = None,
        finish_round: Callable[[TaskRun], Awaitable[None]] | None = None,
        parent_cancel: asyncio.Event | None = None,
    ) -> TaskRun:
        self._accept()
        if background and not self.enabled:
            raise ValueError("后台子任务已关闭")
        task = TaskRun(
            uuid4().hex[:12],
            label,
            worker,
            name=name,
            owner=owner,
            background=background,
            cancel_with_parent=not background or origin.startswith("hook:"),
            origin=origin,
            readonly=readonly,
            cleanup=cleanup,
            finish_round=finish_round,
            parent_cancel=parent_cancel if not background else None,
        )
        self._tasks[task.id] = task
        self._schedule(task, prompt)
        return task

    def _schedule(self, task: TaskRun, prompt: str) -> None:
        task.cancel = asyncio.Event()
        task.handoff = asyncio.get_running_loop().create_future()
        task.started = task.settling = False
        task.job = asyncio.create_task(self._call_worker(task, prompt))
        task.job.add_done_callback(lambda job: self._complete(task, job))

    @staticmethod
    async def _call_worker(task: TaskRun, prompt: str) -> str:
        task.started = True
        try:
            if task.cancel.is_set():
                raise asyncio.CancelledError
            return await task.worker(task, prompt)
        finally:
            task.settling = True
            if task.finish_round is not None:
                await task.finish_round(task)

    def _complete(self, task: TaskRun, job: asyncio.Task[str]) -> None:
        if task.status != "running" or task.job is not job:
            return
        task.end = monotonic()
        if task.approval is not None and not task.approval.respond.done():
            task.approval.respond.cancel()
        task.approval = None
        error = None if job.cancelled() else job.exception()
        if job.cancelled() or task.cancel.is_set():
            task.status = "cancelled"
        elif error is not None:
            task.status = "failed"
            task.error = (
                str(error) if isinstance(error, ValueError) else "子任务执行失败"
            )[:4096]
        else:
            task.status = "completed"
            task.result = job.result()[:32768]
        self.capacity_available()
        if not task.background:
            self._tasks.pop(task.id, None)
            self._dispose(task)
            return
        self._finished[task.id] = None
        self.notices.add(
            task.id,
            task.round,
            task.status,
            "\n".join(
                filter(
                    None, (task.result or task.error, worktree_message(task.workspace))
                )
            ),
            owner=task.owner,
        )
        while len(self._finished) > MAX_RETAINED:
            old = next(iter(self._finished))
            del self._finished[old]
            self._dispose(self._tasks.pop(old))

    @staticmethod
    def _dispose(task: TaskRun) -> None:
        if task.cleanup is not None:
            task.cleanup()
            task.cleanup = None

    async def wait(self, task: TaskRun) -> None:
        await asyncio.gather(asyncio.shield(task.job), return_exceptions=True)
        self._complete(task, task.job)

    def move(self, task: TaskRun, reason: str) -> bool:
        if (
            not self.enabled
            or task.background
            or task.status != "running"
            or task.job.done()
        ):
            return False
        if (
            task.cancel.is_set()
            or (task.approval is not None and not task.approval.respond.done())
            or (task.parent_cancel is not None and task.parent_cancel.is_set())
        ):
            return False
        task.background = True
        task.cancel_with_parent = False
        task.parent_cancel = None
        task.handoff.set_result(reason)
        return True

    def get(self, task_id: str) -> TaskRun:
        task = self._tasks.get(task_id)
        if task is None or not task.background:
            raise ValueError("当前会话没有这个后台任务")
        return task

    def list(self) -> tuple[TaskRun, ...]:
        return tuple(task for task in self._tasks.values() if task.background)

    def stop(self, task_id: str) -> bool:
        return self.cancel(self.get(task_id))

    @staticmethod
    def cancel(task: TaskRun) -> bool:
        if task.status != "running" or task.job.done():
            return False
        if not task.cancel.is_set():
            task.cancel.set()
            if task.started and not task.settling:
                task.job.cancel()
        return True

    def resumable(self, name: str) -> TaskRun:
        for task in reversed(self.list()):
            if task.name and name.casefold() == task.name.casefold():
                if task.status == "completed" and task.origin == "user":
                    return task
                break
        raise ValueError("具名任务需要已完成且仍保留可续派的上下文")

    def resume(self, task: TaskRun, prompt: str, *, owner: str) -> None:
        if self.resumable(task.name) is not task:
            raise ValueError("当前具名任务不能继续")
        self._accept()
        self._finished.pop(task.id, None)
        task.round += 1
        task.owner = owner
        task.start = monotonic()
        task.end = None
        task.status = "running"
        task.result = task.error = task.last_activity = ""
        task.tool_count = task.input_tokens = task.output_tokens = 0
        self._schedule(task, prompt)

    async def cancel_where(self, predicate: Callable[[TaskRun], bool]) -> None:
        targets = [task for task in self._tasks.values() if predicate(task)]
        for task in targets:
            self.cancel(task)
        await asyncio.gather(*(self.wait(task) for task in targets))

    async def close(self) -> None:
        self.closed = True
        await self.cancel_where(lambda task: True)
        for task in self._tasks.values():
            self._dispose(task)
        self._tasks.clear()
        self._finished.clear()
        self.notices = TaskNoticeQueue()

    async def discard_turns(self, surviving: set[str]) -> None:
        affected = [
            task
            for task in self._tasks.values()
            if task.owner and task.owner not in surviving
        ]
        await self.cancel_where(lambda task: task in affected)
        for task in affected:
            self.notices.discard(task.id)
            self._finished.pop(task.id, None)
            self._tasks.pop(task.id, None)
            self._dispose(task)
        self.notices.discard_turns(surviving)
