from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from .manager import Manager
from .models import Worktree, WorktreeError

if TYPE_CHECKING:
    from ..compact.state import SessionContext
    from ..subagent.tasks import TaskRun


class TaskWorkspace:
    def __init__(
        self,
        manager: Manager | None,
        session: SessionContext,
        isolated: bool,
        *,
        team_owner: str = "",
    ) -> None:
        self.manager = manager
        self.source = session.operation_root
        self.source_id = session.checkout_id
        self.isolated = isolated
        self.original = session
        self.base: str | None = None
        self.name = f"agent-a{uuid4().hex[:7]}" if isolated else ""
        self.tree: Worktree | None = None
        self.cleaned = False
        self.held = False
        self.source_hold = ""
        self.team_owner = team_owner
        self.partial = False

    async def prime(self) -> None:
        manager = self.manager
        if manager is None:
            if self.isolated:
                raise WorktreeError("当前仓库无法创建隔离工作树。")
            return
        if self.source_id and not self.source_hold:
            source = next(
                (item for item in manager.list() if item.id == self.source_id), None
            )
            if source is None:
                raise WorktreeError("原任务的工作树已经失效。")
            if self.team_owner:
                if (
                    source.team_owner != self.team_owner
                    or source.path != self.source
                    or not manager.busy(source.name)
                ):
                    raise WorktreeError("队员工作树的占用已经失效。")
                await manager.validate(source)
            else:
                await manager.acquire(source.name, expected_id=self.source_id)
                self.source_hold = source.name
        if self.isolated and self.base is None:
            self.base = await manager.capture(self.source)

    async def prepare(self) -> None:
        try:
            await self.prime()
            if not self.isolated or self.held:
                return
            assert self.manager is not None and self.base is not None
            if self.partial:
                raise WorktreeError("上次删除未完整完成，无法续派。")
            if self.tree is None or self.cleaned:
                self.tree = await self.manager.create(
                    self.name, self.source, base=self.base, manual=False, reuse=False
                )
                self.cleaned = False
            await self.manager.acquire(
                self.name, expected_id=self.tree.id, exclusive=True
            )
            self.held = True
        except BaseException:
            await self.abort()
            raise

    async def begin(self, task: TaskRun) -> SessionContext | None:
        preparation = asyncio.create_task(self.prepare())
        try:
            await asyncio.shield(preparation)
        except asyncio.CancelledError:
            await asyncio.gather(preparation, return_exceptions=True)
            raise
        if self.tree is None:
            return None
        task.workspace = self.details("running")
        return self.original.in_checkout(self.tree.path, self.tree.id)

    def details(self, state: str, reason: str = "") -> dict:
        assert self.tree is not None
        return {
            "name": self.tree.name,
            "path": str(self.tree.path),
            "branch": self.tree.branch,
            "base_commit": self.tree.base_commit,
            "state": state,
            "reason": reason,
            "warnings": list(self.tree.warnings),
        }

    async def _release_source(self) -> None:
        if self.manager is not None and self.source_hold:
            await self.manager.release(self.source_hold)
            self.source_hold = ""

    async def abort(self) -> None:
        try:
            await self._cleanup()
        finally:
            await self._release_source()

    async def _cleanup(self) -> tuple[str, str]:
        if not self.held or self.manager is None or self.tree is None:
            return "kept", ""
        await self.manager.release(self.tree.name)
        self.held = False
        removed = await self.manager.cleanup(self.tree)
        self.cleaned = removed.removed
        self.partial = removed.directory_removed and not removed.branch_removed
        state = "removed" if self.cleaned else "partial" if self.partial else "kept"
        return state, removed.reason

    async def finish(self, task: TaskRun) -> None:
        try:
            state, reason = await self._cleanup()
            if self.tree is not None:
                task.workspace = self.details(state, reason)
        finally:
            await self._release_source()


def worktree_message(workspace: dict | None) -> str:
    if workspace is None:
        return ""
    label = {"removed": "已清理", "partial": "目录已移除，分支保留"}.get(
        workspace["state"], "已保留"
    )
    reason = workspace["reason"]
    return f"工作树{label} {Path(workspace['path'])} · {workspace['branch']}" + (
        f" · {reason}" if reason else ""
    )
