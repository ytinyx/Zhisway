from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..agent.runtime import SessionRuntime
from ..command import CommandError, CommandUsage
from ..compact.state import RecoveryState, SessionContext
from ..config import WorktreeConfig
from ..hooks.engine import HookEngine
from ..instructions import load_instructions
from ..permission.engine import Engine, new_engine
from ..skills import ActiveSkills
from ..skills.service import SkillService
from ..tool import Registry
from ..tool.file_history import FileHistory, HistoryError
from ..worktree.manager import Manager, git, ignored_worktree_directory
from ..worktree.models import Removal, Worktree, WorktreeError
from ..worktree.session import Selection
from ..worktree.setup import LOCAL_SETTINGS

if TYPE_CHECKING:
    from .app import ZhiswayApp


@dataclass
class Bindings:
    registry: Registry
    permissions: Engine | None
    skills: SkillService | None
    hooks: HookEngine | None
    instructions: str


async def worktree_permission(
    parent: Engine | None, root: Path, source: Path
) -> Engine:
    base = parent or new_engine(source)
    tracked = await git(root, "ls-files", "--", LOCAL_SETTINGS)
    return base.in_checkout(root, local_enabled=not tracked)


class WorktreeCommands:
    def __init__(
        self,
        app: ZhiswayApp,
        config: WorktreeConfig | None,
        initial: Path | None = None,
    ) -> None:
        self.app = app
        self.config = config
        self.initial = initial
        self.manager: Manager | None = None
        self.reason = "当前目录未启用工作树管理。"
        self.current: Worktree | None = None
        self._base: Bindings | None = None
        self._scan: asyncio.Task | None = None

    async def open(self, session: SessionContext) -> None:
        try:
            self.manager = await Manager.open(session.work_dir, self.config)
        except WorktreeError as error:
            self.reason = str(error)
            if self.initial is not None:
                raise
            return
        if self.initial is None:
            self._start_scan()

    def _start_scan(self) -> None:
        assert self.manager is not None
        self._scan = asyncio.create_task(self.manager.sweep())

    async def close(self) -> None:
        if self.manager is not None:
            await self.detach()
            if self._scan is not None:
                await self._scan
            await self.manager.close()

    def _initial_bindings(self) -> Bindings:
        app = self.app
        if self._base is None:
            self._base = Bindings(
                app._tools,
                app._permission_engine,
                app._skills,
                app._hooks,
                app._instructions,
            )
        return self._base

    async def _prepare(self, tree: Worktree) -> Bindings:
        app = self.app
        base = self._initial_bindings()
        registry = base.registry.relocated(tree.path)
        permissions = await worktree_permission(
            base.permissions, tree.path, tree.source
        )
        skills = None
        if base.skills is not None:
            skills = SkillService(
                tree.path, registry, user_home=base.skills.catalog.user_home
            )
            skills.reload(app._commands.keys(excluding="extensions"))
        hooks = (
            HookEngine.load(
                tree.path,
                home=base.hooks.trust.path.parent.parent,
                secrets=app._secrets,
            )
            if base.hooks is not None
            else None
        )
        if hooks is not None and app._catalog is not None:
            hooks.bind_subagents(app._start_hook_task, app._role_binding)
        return Bindings(
            registry, permissions, skills, hooks, load_instructions(tree.path)
        )

    def _apply(
        self, runtime: SessionRuntime, tree: Worktree | None, bindings: Bindings
    ) -> None:
        app = self.app
        runtime.session = (
            runtime.session.in_checkout(tree.path, tree.id)
            if tree is not None
            else runtime.session.in_original()
        )
        runtime.instructions = bindings.instructions
        runtime.active_skills = ActiveSkills()
        runtime.recovery = RecoveryState()
        runtime.reset_anchor()
        self.current = tree
        app._session = runtime.session
        app._tools = bindings.registry
        app._permission_engine = bindings.permissions
        app._skills = bindings.skills
        app._hooks = bindings.hooks
        if app._skills is not None:
            app._skills.on_reload = app._publish_skills
        app._publish_skills()

    async def detach(self) -> None:
        if self.manager is not None and self.current is not None:
            await self.manager.release(self.current.name)
            self.current = None

    async def reset(self, runtime: SessionRuntime) -> None:
        await self.detach()
        if self._base is not None:
            self._apply(runtime, None, self._base)

    async def start_initial(self, runtime: SessionRuntime) -> None:
        if self.initial is None:
            return
        assert self.manager is not None
        candidates = [
            tree
            for tree in self.manager.list()
            if self.initial.is_relative_to(tree.path)
        ]
        if len(candidates) != 1:
            raise WorktreeError("当前目录未登记为可用的工作树。")
        await self._enter(runtime, candidates[0].name)
        self._start_scan()

    async def restore(self, runtime: SessionRuntime) -> None:
        await self.reset(runtime)
        try:
            selection = Selection.load(runtime.session)
            if selection is None:
                return
            if self.manager is None:
                raise WorktreeError(self.reason)
            tree = await selection.acquire(self.manager)
            try:
                bindings = await self._prepare(tree)
                await self._settle(runtime.session.in_checkout(tree.path, tree.id))
            except BaseException:
                await self.manager.release(tree.name)
                raise
        except (WorktreeError, OSError, ValueError, HistoryError) as error:
            try:
                Selection.clear(runtime.session)
            except OSError:
                self.app._command_ui.output("无法清除会话的工作树选择文件。")
            self.app._command_ui.output(f"{error} 已回到原工作目录。")
        else:
            self._apply(runtime, tree, bindings)
            self.app._command_ui.output(f"已恢复工作树 {tree.name}  {tree.path}")

    @staticmethod
    async def _settle(session: SessionContext) -> None:
        history = FileHistory(session)
        if history.pending.exists() or history.pointer.exists():
            await asyncio.to_thread(history.settle)

    async def _enter(self, runtime: SessionRuntime, name: str) -> Worktree:
        assert self.manager is not None
        if self.current is not None:
            raise WorktreeError("请先退出当前工作树。")
        await self._settle(runtime.session)
        tree = await self.manager.acquire(name, exclusive=True, retain=True)
        try:
            selection = await Selection.capture(
                self.manager, runtime.session, tree, runtime.session.operation_root
            )
            bindings = await self._prepare(tree)
            await self._settle(runtime.session.in_checkout(tree.path, tree.id))
            selection.save(runtime.session)
        except BaseException:
            await self.manager.release(tree.name)
            raise
        await runtime.hook_state.cancel_tasks()
        self._apply(runtime, tree, bindings)
        return tree

    async def run(self, raw: str) -> None:
        app = self.app
        args = raw.split()
        if not args:
            raise CommandUsage
        action, *values = args
        if self.manager is None or app._runtime is None:
            raise CommandError(self.reason)
        manager = self.manager
        runtime = app._runtime
        output = app._command_ui.output
        try:
            if action == "list" and not values:
                rows = []
                for tree in manager.list():
                    status = "  当前" if tree is self.current else ""
                    if manager.busy(tree.name):
                        status += "  使用中"
                    if tree.incomplete:
                        status += "  待处理分支"
                    rows.append(f"{tree.name}  {tree.path}  {tree.branch}{status}")
                output("\n".join(rows) or "没有已登记的工作树。")
            elif action == "create" and len(values) == 1:
                tree = await manager.create(values[0], runtime.session.operation_root)
                output(
                    "\n".join(
                        [
                            f"工作树 {tree.name}  {tree.path}  {tree.branch}",
                            *tree.warnings,
                        ]
                    )
                )
                if not await ignored_worktree_directory(manager):
                    output("请将 /.zhisway/worktrees/ 加入仓库的 Git 忽略规则。")
            elif action == "enter" and len(values) == 1:
                tree = await self._enter(runtime, values[0])
                output(f"已进入工作树 {tree.name}  {tree.path}")
            elif action == "exit":
                await self._exit(runtime, values)
            elif action == "remove" and (
                len(values) == 1 or (len(values) == 2 and values[1] == "--discard")
            ):
                if self.current is not None and self.current.name == values[0]:
                    raise WorktreeError("当前工作树请用 /worktree exit 退出后删除。")
                _output_removal(
                    output, await manager.remove(values[0], discard=len(values) == 2)
                )
            else:
                raise CommandUsage
        except (WorktreeError, HistoryError, OSError, ValueError) as error:
            raise CommandError(str(error)) from error

    async def _exit(self, runtime: SessionRuntime, flags: list[str]) -> None:
        if len(set(flags)) != len(flags) or set(flags) - {"--remove", "--discard"}:
            raise CommandUsage
        remove, discard = "--remove" in flags, "--discard" in flags
        if discard and not remove:
            raise CommandUsage
        if self.manager is None or self.current is None or self._base is None:
            raise WorktreeError("当前会话没有进入工作树。")
        await self._settle(runtime.session)
        tree = self.current
        if remove:
            report = await self.manager.remove(
                tree.name, discard=discard, own_hold=True
            )
            _output_removal(self.app._command_ui.output, report)
            if not report.directory_removed:
                return
            self.current = None
        try:
            Selection.clear(runtime.session)
        except OSError:
            if not remove:
                raise
            self.app._command_ui.output("工作树已经删除，下次恢复时会清理失效选择。")
        await runtime.hook_state.cancel_tasks()
        await self.detach()
        self._apply(runtime, None, self._base)
        self.app._command_ui.output(f"已回到原工作目录 {runtime.session.work_dir}")


def _output_removal(output, report: Removal) -> None:
    directory = "工作树已移除" if report.directory_removed else "工作树保留"
    branch = "分支已移除" if report.branch_removed else "分支保留"
    output(f"{directory}，{branch}。{report.reason}")
