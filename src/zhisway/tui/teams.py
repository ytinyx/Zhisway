from __future__ import annotations

import os
from typing import TYPE_CHECKING

from textual.screen import ModalScreen
from textual.widgets import TextArea

from ..agent.runtime import SessionRuntime
from ..command import CommandError, CommandUsage
from ..config import TeamConfig
from ..teams.context import TeamContext
from ..teams.manager import TeamManager
from ..teams.models import Team, TeamError
from ..teams.tasks import TaskBoard
from ..worktree.manager import git
from ..worktree.models import WorktreeError
from .dialogs import ConfirmAction

if TYPE_CHECKING:
    from .app import ZhiswayApp


class TeamCommands:
    def __init__(self, app: ZhiswayApp, config: TeamConfig | None) -> None:
        self.app = app
        self.config = config or TeamConfig()
        self.coordinator = self.config.coordinator_mode and os.getenv(
            "ZHISWAY_COORDINATOR_MODE", ""
        ).strip().lower() in {"1", "true"}
        self.manager: TeamManager | None = None
        self.reason = "当前目录未启用团队管理。"
        self._scheduled = False
        self._reserved = False
        self._input = ""

    async def open(self) -> None:
        worktrees = self.app._worktrees.manager
        if worktrees is None:
            self.reason = self.app._worktrees.reason
            return
        try:
            await git(worktrees.root, "check-ignore", "-q", "--", ".zhisway/teams/")
            if await git(worktrees.root, "ls-files", "--", ".zhisway/teams"):
                raise WorktreeError("团队目录含有已跟踪的文件。")
        except WorktreeError:
            self.reason = (
                "请先将 .zhisway/teams/ 加入 Git 忽略规则并确保其中没有已跟踪的文件。"
            )
            return
        try:
            self.manager = TeamManager(worktrees, notify=self.schedule)
        except (TeamError, OSError) as error:
            self.reason = f"团队目录不可用 · {error}"

    def scope(self) -> TeamContext | None:
        if self.app._runtime is None or self.manager is None and not self.coordinator:
            return None
        return TeamContext(
            self.manager,
            self.app._runtime,
            coordinator=self.coordinator,
            fork=self.config.fork_teammate,
            approve=self.app._show_approval,
            dispatched=self._dispatched,
        )

    def status(self) -> str:
        labels = ["协调者"] if self.coordinator else []
        if self.manager is not None and self.manager.team is not None:
            labels.append(f"团队 {self.manager.team.slug}")
        return " · ".join(labels)

    def schedule(self) -> None:
        if not self._scheduled and self.manager is not None:
            self._scheduled = True
            self.app.call_next(self._wake)

    def _wake(self) -> None:
        from .app import SessionState

        self._scheduled = False
        app = self.app
        app._refresh_status()
        if (
            self.manager is None
            or self.manager.team is None
            or app._runtime is None
            or app.state is not SessionState.IDLE
            or app._approval is not None
            or app._closing_task is not None
            or app._runtime.rewind_pending
            or isinstance(app.screen, ModalScreen)
            or app.query_one("#input", TextArea).text.strip()
            or self._input
        ):
            return
        team = self.manager.team
        if (
            team.status != "active"
            or team.lead_session != app._runtime.session.session_id
        ):
            return
        try:
            events = self.manager.mailbox(team).unread("lead")
            ids = {event.id for event in events}
            if not ids - set(team.attempted):
                return
            team.attempted = [event.id for event in events]
            self.manager.store.save(team)
        except (TeamError, OSError) as error:
            app._command_ui.output(f"团队更新待投递 · {error}")
            return
        senders = {member.id: member.name for member in team.members.values()}
        names = ", ".join(
            dict.fromkeys(senders.get(event.sender, event.sender) for event in events)
        )
        self._reserved = True
        app._start_turn(f"团队更新 · {names}", origin="team")

    def preempt(self, text: str) -> bool:
        if not self._reserved or self.app._turn_cancel is None:
            return False
        self._input = text
        self.app._turn_cancel.set()
        return True

    def _dispatched(self) -> None:
        self._reserved = False

    async def _submit_pending(self) -> None:
        text, self._input = self._input, ""
        if text and self.app._closing_task is None:
            await self.app.submit(text)

    def turn_finished(self) -> None:
        self._reserved = False
        if self._input:
            self.app.call_next(self._submit_pending)
        else:
            self.schedule()

    async def detach(self, runtime: SessionRuntime) -> None:
        self._reserved = False
        self._input = ""
        if self.manager is not None:
            team = self.manager.team
            if team is not None and team.lead_session == runtime.session.session_id:
                await self.manager.pause(team)

    async def enter_plan(self) -> None:
        if self.manager is not None:
            await self.manager.suspend_rounds()

    def _owner(self, team: Team) -> None:
        runtime = self.app._runtime
        if (
            runtime is None
            or team.lead_session != runtime.session.session_id
            or team.archive_root != str(runtime.session.work_dir)
        ):
            raise CommandError("请先恢复创建团队的 Lead 会话。")

    async def run(self, raw: str) -> None:
        from .app import SessionState
        from .stream import _agent

        if self.manager is None:
            raise CommandError(self.reason)
        manager = self.manager
        args = raw.split()
        output = self.app._command_ui.output
        try:
            if args == ["list"]:
                teams = manager.store.list()
                for team in teams:
                    output(
                        f"{team.slug} · {team.status} · {team.backend} · {len(team.members)} 名成员"
                    )
                for error in manager.store.errors:
                    output(error)
                if not teams and not manager.store.errors:
                    output("当前仓库没有团队。")
                return
            if len(args) == 2 and args[0] == "info":
                team = manager.store.get(args[1])
                output(
                    f"{team.slug} · {team.status} · {team.backend} · 目标 {team.target}"
                )
                for member in team.members.values():
                    output(
                        f"{member.name} · {member.status} · {member.branch} · {member.path}"
                    )
                for result in team.retained.values():
                    output(f"保留 · {result}")
                board = TaskBoard(manager.store.path(team.slug).parent / "tasks.json")
                for task in board.list():
                    output(f"{task['id']} · {task['status']} · {task['title']}")
                return
            if (
                self.app.state is not SessionState.IDLE
                or self.app._approval is not None
            ):
                raise CommandError("请在当前回合和审批结束后管理团队。")
            if len(args) == 2 and args[0] == "resume":
                team = manager.store.get(args[1])
                self._owner(team)
                assert self.app._runtime is not None
                await manager.attach(self.app._runtime.session, team.slug)
                agent = _agent(self.app)
                assert agent._team is not None
                agent._team.bind(agent, self.app.mode)
                self.schedule()
                output(f"已接管团队 {team.slug}。")
            elif len(args) == 2 and args[0] == "kill":
                if manager.team is None:
                    raise CommandError("没有已连接团队。")
                member = await manager.kill(manager.team, args[1])
                output(f"已停止 {member.name} · {member.branch} · {member.path}")
            elif (
                len(args) in (2, 3)
                and args[0] == "delete"
                and args[2:] in ([], ["--force"])
            ):
                team = (
                    manager.team
                    if manager.team and manager.team.slug == args[1]
                    else manager.store.get(args[1])
                )
                self._owner(team)
                self._confirm_delete(team, force=len(args) == 3)
            else:
                raise CommandUsage()
        except (TeamError, WorktreeError, OSError) as error:
            raise CommandError(str(error)) from None

    def _confirm_delete(self, team: Team, *, force: bool) -> None:
        from .app import SessionState

        async def finish(accepted: bool | None) -> None:
            if not accepted or self.manager is None:
                self.schedule()
                return
            self.app.state = SessionState.MAINTENANCE
            try:
                retained = await self.manager.close(team, force=force)
                output = self.app._command_ui.output
                if retained:
                    output(f"已停止团队 {team.slug}，以下项目待清理。")
                    for detail in retained.values():
                        output(f"保留 · {detail}")
                else:
                    output(f"已停止并清理团队 {team.slug}。")
            except (TeamError, WorktreeError, OSError) as error:
                self.app._command_ui.output(str(error))
            finally:
                self.app.state = SessionState.IDLE
                self.app._refresh_status()
                self.schedule()

        scope = "\n".join(
            f"{m.name} · {m.branch} · {m.path}" for m in team.members.values()
        )
        prefix = "取消运行中的队员并检查清理" if force else "检查并清理空闲队员"
        self.app.push_screen(
            ConfirmAction(f"{prefix} · 团队 {team.slug}\n{scope}"), finish
        )
