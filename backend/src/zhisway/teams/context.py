from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..llm import ToolCall
from ..permission import Mode
from ..tool import Registry, Result, parse_arguments
from ..tool.agent_tool import AgentTool
from ..tool.team_tools import NAMES, READ, TeamTool
from ..worktree.manager import git
from ..worktree.models import WorktreeError
from . import coordinator
from .manager import TeamManager
from .models import Member, Team, TeamError
from .tasks import TaskBoard

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..agent import Agent
    from ..agent.event import ApprovalRequest
    from ..agent.runtime import SessionRuntime

COORDINATOR_TOOLS = NAMES | {
    "agent",
    "task_list",
    "task_get",
    "task_stop",
    "read_file",
    "glob",
    "grep",
    "bash",
}


@dataclass(frozen=True)
class Inbox:
    team: Team | None = None
    recipient: str = ""
    ids: tuple[str, ...] = ()
    text: str = ""


class TeamContext:
    foreground_only = False

    def __init__(
        self,
        manager: TeamManager | None,
        runtime: SessionRuntime,
        *,
        member: Member | None = None,
        coordinator: bool = False,
        fork: bool = False,
        approve: Callable[[ApprovalRequest], None] | None = None,
        dispatched: Callable[[], None] | None = None,
    ) -> None:
        self.manager = manager
        self.runtime = runtime
        self.member = member
        self.coordinator = coordinator
        self.fork = fork
        self.approve = approve
        self.dispatched = dispatched
        self.bound_team = (
            manager.team.id if member is not None and manager and manager.team else None
        )

    @property
    def actor(self) -> str:
        return self.member.id if self.member else "lead"

    def team(self) -> Team | None:
        team = self.manager.team if self.manager else None
        if team is None or team.status != "active":
            return None
        if self.member is not None:
            return (
                team
                if team.id == self.bound_team
                and team.members.get(self.member.name) is self.member
                else None
            )
        return team if team.lead_session == self.runtime.session.session_id else None

    def effective_mode(self, mode: Mode) -> Mode:
        if (
            self.member is not None
            and self.member.plan_required
            and self.member.plan.get("state") != "approved"
        ):
            return Mode.PLAN
        return mode

    def visible(self, name: str) -> bool:
        if self.coordinator and name not in COORDINATOR_TOOLS:
            return False
        if name not in NAMES:
            return True
        if name == "team_create":
            return self.can_create_team()
        return self.team() is not None and (
            name != "team_delete" or self.member is None
        )

    def can_create_team(self) -> bool:
        return self.manager is not None and self.member is None

    def can_start_member(self) -> bool:
        return self.runtime.tasks.enabled

    def delegation_agent(self, agent: Agent) -> Agent:
        return agent

    def registry(self, registry: Registry) -> Registry:
        # Overlay the Lead's extended agent declaration without mutating the project registry.
        names = registry.names() - NAMES
        extended = self.member is None and (
            self.manager is not None or self.can_create_team()
        )
        excluded = {"agent"} if extended else set()
        new = registry.scoped(names - excluded)
        if extended and registry.get("agent") is not None:
            new.register(AgentTool(teams=True, foreground_only=self.foreground_only))
        for name in sorted(NAMES):
            new.register(TeamTool(name))
        return new

    def plan_protocol(self, call: ToolCall) -> bool:
        if (
            call.name != "team_send_message"
            or self.member is None
            or self.team() is None
        ):
            return False
        args = parse_arguments(call.input)
        return args.get("to") == "lead" and args.get("type") in (
            "plan_request",
            "shutdown_response",
        )

    def refusal(self, call: ToolCall, mode: Mode) -> str | None:
        if not self.visible(call.name):
            return "当前会话没有该团队操作权限。"
        if self.member is not None and (
            self.team() is None or self.member.status == "retiring"
        ):
            return "成员正在退出或已失去团队归属。"
        if call.name == "agent" and self.member is not None:
            args = parse_arguments(call.input)
            if (
                args.get("team_name")
                or args.get("run_in_background")
                or not args.get("subagent_type")
            ):
                return "成员只允许同步委派一个普通角色。"
        if (
            self.coordinator
            and call.name == "agent"
            and not parse_arguments(call.input).get("team_name")
        ):
            return "协调者只通过团队工作树派发任务。"
        if self.coordinator and call.name == "bash":
            try:
                args = coordinator.command(parse_arguments(call.input).get("command"))
            except TeamError as error:
                return str(error)
            if args[0] == "merge" and mode is Mode.PLAN:
                return "Plan 模式禁止 Git 合并。"
        return None

    def confirmation(self, call: ToolCall) -> bool:
        if call.name == "team_delete":
            return True
        if call.name == "team_task_update":
            return bool(parse_arguments(call.input).get("prepare_checkout"))
        if self.coordinator and call.name == "bash":
            return (
                coordinator.command(parse_arguments(call.input).get("command"))[0]
                == "merge"
            )
        return False

    def bind(self, agent: Agent, mode: Mode) -> None:
        if self.member is None and self.manager is not None:
            from .member import execute_member

            manager = self.manager
            self.runtime.tasks.other_running = manager.backend.running
            self.runtime.tasks.capacity_available = manager.drive
            manager.other_running = lambda: self.runtime.tasks.running

            async def run(team: Team, member: Member) -> str:
                return await execute_member(
                    manager, team, member, agent, mode, self.approve
                )

            manager.runner = run

    def snapshot(self, budget: int) -> Inbox:
        team = self.team()
        if team is None or self.manager is None:
            return Inbox()
        try:
            received = self.manager.mailbox(team).unread(self.actor)
        except TeamError:
            return Inbox()
        rows = []
        ids = []
        used = 110
        for item in received:
            if (
                self.member is not None
                and item.kind == "plan_response"
                and self.member.plan.get("round") == self.member.round_id
            ):
                continue
            row = json.dumps(
                {
                    "id": item.id,
                    "from": item.sender,
                    "type": item.kind,
                    "summary": item.summary,
                    "content": item.content,
                    "payload": item.payload,
                },
                ensure_ascii=False,
            )
            row = row.replace("<", "\\u003c").replace(">", "\\u003e")
            size = len(row.encode("utf-8")) + 1
            if size > 4500:
                row = (
                    json.dumps(
                        {
                            "id": item.id,
                            "from": item.sender,
                            "type": item.kind,
                            "summary": item.summary[:160],
                            "content": item.content[:680],
                            "payload": item.payload,
                            "truncated": True,
                        },
                        ensure_ascii=True,
                    )
                    .replace("<", "\\u003c")
                    .replace(">", "\\u003e")
                )
                if len(row) > 4500:
                    row = (
                        json.dumps(
                            {
                                "id": item.id,
                                "from": item.sender,
                                "type": item.kind,
                                "content": item.content[:200],
                                "payload": item.payload,
                                "truncated": True,
                            },
                            ensure_ascii=True,
                        )
                        .replace("<", "\\u003c")
                        .replace(">", "\\u003e")
                    )
                size = len(row) + 1
            if used + size > budget:
                break
            used += size
            rows.append(row)
            ids.append(item.id)
        tag = "incoming-messages" if self.member else "team-update"
        return Inbox(
            team,
            self.actor,
            tuple(ids),
            f"<{tag}>\n" + "\n".join(rows) + f"\n</{tag}>" if ids else "",
        )

    def confirm(self, inbox: Inbox) -> None:
        if self.dispatched is not None:
            self.dispatched()
        if inbox.ids and inbox.team is not None and self.manager is not None:
            try:
                self.manager.mailbox(inbox.team).ack(inbox.recipient, list(inbox.ids))
                self.manager.delivered(inbox.team, inbox.recipient)
            except TeamError:
                self.manager.notify()

    def instructions(self) -> str:
        if self.member is not None:
            member = self.member
            return (
                f"你是团队成员 {member.name}，成员 ID {member.id}。"
                "用 team_send_message 向队友或 lead 报告。计划需审批时用 plan_request 提交，收到批准后再执行修改。"
                "在自己的工作树执行，交接时登记分支和提交。"
            )
        if self.coordinator:
            return "你是协调者。按调查、综合、实施、验证四阶段组织队员。通过团队任务和消息协调，使用受控 Git 收敛。"
        return ""

    async def execute(self, call: ToolCall, mode: Mode) -> Result:
        mode = self.effective_mode(mode)
        try:
            if problem := self.refusal(call, mode):
                raise TeamError(problem)
            if (
                mode is Mode.PLAN
                and call.name not in READ
                and not self.plan_protocol(call)
            ):
                raise TeamError("Plan 模式禁止此操作。")
            args = parse_arguments(call.input)
            if call.name == "bash":
                return Result(await self.git_command(args["command"]))
            value = await self.handle(call.name, args)
            return Result(json.dumps(value, ensure_ascii=False))
        except (
            WorktreeError,
            TeamError,
            OSError,
            KeyError,
            TypeError,
            ValueError,
        ) as error:
            return Result(str(error), is_error=True)

    async def handle(self, name: str, args: dict):
        if self.manager is None:
            raise TeamError("当前仓库未启用团队管理。")
        if name == "team_create":
            self.validate_backend(args.get("backend", "in-process"))
            team = await self.manager.create(self.runtime.session, args["name"])
            self.manager.notify()
            return {
                "id": team.id,
                "name": team.slug,
                "backend": team.backend,
                "status": team.status,
            }
        team = self.team()
        if team is None:
            raise TeamError("没有已连接团队。")
        if name == "team_delete":
            if args["name"] != team.slug:
                raise TeamError("只能删除当前团队。")
            preserved = await self.manager.close(team, force=args.get("force", False))
            return {"team": team.slug, "retained": preserved}
        if name == "team_send_message":
            return self._message(team, args)
        board = TaskBoard(self.manager.store.path(team.slug).parent / "tasks.json")
        if name == "team_task_get":
            row = asdict(board.get(args["task_id"]))
            row["is_ready"] = board.ready(args["task_id"])
            row["checkout_ready"] = await self._checkout_ready(team, row, self.member)
            return row
        if name == "team_task_list":
            rows = board.list(args.get("status"))
            for row in rows:
                row["checkout_ready"] = await self._checkout_ready(
                    team, row, self.member
                )
            return rows
        if args.get("assignee") and args["assignee"] != "lead":
            args["assignee"] = self.manager.resolve(team, args["assignee"]).name
        if name == "team_task_create":
            if self.member is not None and args.get("assignee") not in (
                None,
                "",
                self.member.name,
            ):
                raise TeamError("成员只能把新任务分配给自己。")
            return asdict(board.create(**args))
        if name != "team_task_update":
            raise TeamError("未知团队操作。")
        task_id = args.pop("task_id")
        assigned = args.get("assignee") or board.get(task_id).assignee
        if prepare := args.pop("prepare_checkout", None):
            if self.member is not None or args:
                raise TeamError("只有 Lead 能单独请求准备交付。")
            member = self.manager.resolve(team, prepare)
            await self._prepare(team, board.get(task_id).required_commits, member)
            return {"task_id": task_id, "prepared": member.name}
        actor = self.member.name if self.member else "lead"
        if args.get("status") == "in_progress":
            target = (
                self.member
                if self.member
                else (
                    self.manager.resolve(team, assigned)
                    if assigned and assigned != "lead"
                    else None
                )
            )
            args["verified_commits"] = await self._commits(
                team, board.get(task_id).required_commits, target
            )
        return asdict(board.update(task_id, actor, **args))

    @staticmethod
    def validate_backend(backend: str) -> None:
        if backend in ("tmux", "iterm2", "pane"):
            raise TeamError("分窗后端尚未启用。")
        if backend != "in-process":
            raise TeamError("未知团队后端。")

    def _message(self, team: Team, args: dict) -> dict:
        assert self.manager is not None
        target = args["to"]
        kind = args.get("type", "text")
        actor = self.actor
        if "retry_message_id" in args:
            if kind != "text":
                raise TeamError("只能重试文字消息。")
            return self.manager.retry(team, actor, args["retry_message_id"])
        if kind == "text":
            return self.manager.send(
                team, actor, target, args.get("summary", ""), args.get("message", "")
            )
        if kind == "plan_request" and target == "lead":
            return {
                "request_id": self.manager.submit_plan(team, actor, args["message"])
            }
        if kind == "plan_approval_response":
            self.manager.decide_plan(
                team,
                actor,
                target,
                args["request_id"],
                args["approve"],
                args.get("feedback", ""),
            )
        elif kind == "shutdown_request":
            return {"request_id": self.manager.shutdown_request(team, actor, target)}
        elif kind == "shutdown_response" and target == "lead":
            self.manager.shutdown_response(
                team,
                actor,
                args["request_id"],
                args["approve"],
                args.get("feedback", ""),
            )
        else:
            raise TeamError("报文类型或收件人不符合要求。")
        return {"delivered": True}

    async def _commits(
        self, team: Team, commits: list[str], member: Member | None
    ) -> list[str]:
        if not commits:
            return []
        root = (
            Path(member.path)
            if member is not None
            else self.runtime.session.operation_root
        )
        if member is not None:
            assert self.manager is not None
            await self.manager._owned_tree(team, member)
        ready = []
        for commit in commits:
            if not coordinator.HASH.fullmatch(commit):
                raise TeamError("无效的交付提交。")
            try:
                await git(root, "merge-base", "--is-ancestor", commit, "HEAD")
            except WorktreeError:
                continue
            ready.append(commit)
        return ready

    async def _checkout_ready(
        self, team: Team, row: dict, member: Member | None
    ) -> bool:
        if member is None and row["assignee"] not in ("", "lead"):
            assert self.manager is not None
            member = self.manager.resolve(team, row["assignee"], retired=True)
        return row["required_commits"] == await self._commits(
            team, row["required_commits"], member
        )

    async def _prepare(self, team: Team, commits: list[str], member: Member) -> None:
        assert self.manager is not None
        async with self.manager._gate:
            self.manager._active(team)
            if (
                member.status not in ("idle", "interrupted")
                or self.manager.backend.jobs.get(member.id) is not None
                and not self.manager.backend.jobs[member.id].done()
            ):
                raise TeamError("仅可为不运行的成员准备交付。")
            tree = await self.manager._owned_tree(team, member)
            for commit in commits:
                if not isinstance(commit, str) or not coordinator.HASH.fullmatch(
                    commit
                ):
                    raise TeamError("无效的交付提交。")
                for origin in team.members.values():
                    try:
                        await git(
                            tree.path,
                            "merge-base",
                            "--is-ancestor",
                            commit,
                            f"refs/heads/{origin.branch}",
                        )
                    except WorktreeError:
                        continue
                    break
                else:
                    raise TeamError("找不到交付提交对应的队员分支。")
            previous = member.status
            member.status = "preparing"
            try:
                for commit in commits:
                    if not await self._commits(team, [commit], member):
                        try:
                            await coordinator.merge(tree.path, commit)
                        except TeamError as error:
                            raise TeamError(
                                f"{error} · {tree.branch} · {tree.path}"
                            ) from error
            finally:
                member.status = previous
                self.manager.drive()

    async def git_command(self, raw: str) -> str:
        args = coordinator.command(raw)
        root = self.runtime.session.operation_root
        if args[0] != "merge":
            return await git(root, *args)
        team = self.team()
        if self.manager is None or team is None:
            raise TeamError("合并需要已连接的团队。")
        async with self.manager._gate:
            self.manager._active(team)
            if (
                await git(root, "symbolic-ref", "--quiet", "HEAD")
            ).strip() != team.target:
                raise TeamError("当前 checkout 不是团队指定的集成目标。")
            member = next(
                (item for item in team.members.values() if item.branch == args[1]), None
            )
            if member is None or member.status not in ("idle", "interrupted"):
                raise TeamError("只能收敛已空闲的本队成员分支。")
            tree = await self.manager._owned_tree(team, member)
            try:
                return await coordinator.merge(root, await coordinator.head(tree.path))
            except TeamError as error:
                raise TeamError(f"{error} · {tree.branch} · {tree.path}") from error
