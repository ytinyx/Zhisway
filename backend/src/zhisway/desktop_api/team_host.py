"""Keep a desktop Lead's team resources alive between chat turns."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

from ..agent import Agent
from ..agent.event import ApprovalRequest
from ..agent.runtime import SessionRuntime
from ..application.workspace import Workspace, workspace_resources, worktree_permission
from ..compact.state import SessionContext
from ..config import ProviderConfig, effective_context_window
from ..hooks.engine import HookEngine
from ..instructions import load_instructions
from ..llm import Provider, mask_credentials, new_provider
from ..llm.call_log import ModelCallLog
from ..permission import Mode, Outcome
from ..skills.executor import ForkProfiles
from ..subagent.dispatch import _endpoint_approval, _resolve_model
from ..teams.context import TeamContext
from ..teams.manager import TeamManager
from ..teams.member import endpoint_key, execute_member
from ..teams.models import Member, Team, TeamError
from ..teams.persistence import TeamStore
from ..teams.tasks import TaskBoard
from ..tool.agent_tool import AgentTool
from ..worktree.manager import Manager, checkouts, common_dir, git
from ..worktree.models import WorktreeError
from .subagents import load_subagent_catalog
from .tool_settings import ToolSettingsError


def _public(value, secrets: tuple[str, ...]):
    if isinstance(value, str):
        return mask_credentials(value, secrets)
    if isinstance(value, list):
        return [_public(item, secrets) for item in value]
    if isinstance(value, dict):
        return {key: _public(item, secrets) for key, item in value.items()}
    return value


def _summary(team: Team) -> dict:
    return {
        "id": team.id,
        "slug": team.slug,
        "name": team.name,
        "status": team.status,
        "backend": team.backend,
    }


def _owned(team: Team, lead: SessionContext) -> bool:
    return (
        team.lead_session == lead.session_id
        and Path(team.archive_root) == lead.work_dir
    )


def _empty(teams: list[dict], *, available: bool = True, reason: str = "") -> dict:
    return {
        "available": available,
        "reason": reason,
        "team": None,
        "teams": teams,
        "members": [],
        "tasks": [],
        "messages": [],
        "approvals": [],
        "roles": [],
    }


@dataclass
class PendingApproval:
    request: ApprovalRequest
    member: str
    followup: Callable[[], Awaitable[None]] | None = None

    def view(self) -> dict:
        try:
            args = json.loads(self.request.details)
        except (ValueError, TypeError):
            args = None
        return {
            "member": self.member,
            "name": self.request.name,
            "args": args if isinstance(args, dict) else {},
            "disclosure": "" if isinstance(args, dict) else self.request.details,
            "reason": self.request.reason,
        }


class DesktopTeamScope(TeamContext):
    """Link a Lead turn without replacing the stable member runner."""

    foreground_only = True

    def __init__(
        self,
        runtime: SessionRuntime,
        *,
        host: TeamHost | None = None,
        create_team: Callable[[str], Awaitable[TeamHost]] | None = None,
    ) -> None:
        super().__init__(None, runtime)
        self._host: TeamHost | None = None
        self._create_team = create_team
        if host is not None:
            self._attach(host)

    def _attach(self, host: TeamHost) -> None:
        if not _owned(host._active(), self.runtime.session):
            raise TeamError("当前会话没有此团队的 Lead 权限。")
        self._host = host
        self.manager = host.manager
        self.approve = host._approval

    def delegation_agent(self, agent: Agent) -> Agent:
        return self._host.lead if self._host is not None else agent

    def visible(self, name: str) -> bool:
        return name != "team_delete" and super().visible(name)

    def bind(self, agent: Agent, mode: Mode) -> None:
        self._wire_capacity()

    def _wire_capacity(self) -> None:
        if self.manager is not None:
            self.runtime.tasks.other_running = self.manager.backend.running
            self.runtime.tasks.capacity_available = self.manager.drive
            self.manager.other_running = lambda: self.runtime.tasks.running

    def can_create_team(self) -> bool:
        return self._create_team is not None and self._host is None

    def can_start_member(self) -> bool:
        return self.team() is not None

    def instructions(self) -> str:
        if team := self.team():
            return (
                f"你是团队 {team.slug} 的 Lead。用 agent 的 team_name 和 name 派员，"
                "并用团队任务与消息跟进。独立小任务也可直接调用 agent。"
            )
        if self.can_create_team():
            return (
                "对话中的独立小任务可直接调用 agent。用户要求组队协作时，先调用 "
                "team_create 创建团队，再用 agent 的 team_name 和 name 派员，并用团队任务与消息跟进。"
            )
        return ""

    async def handle(self, name: str, args: dict):
        if name != "team_create":
            return await super().handle(name, args)
        if self._create_team is None or self._host is not None:
            raise TeamError("当前会话不能创建另一个团队。")
        self.validate_backend(args.get("backend", "in-process"))
        host = await self._create_team(args["name"])
        self._attach(host)
        self._wire_capacity()
        team = host._active()
        return {**_summary(team), "name": team.slug}


class TeamHost:
    def __init__(
        self,
        manager: TeamManager,
        lead: Agent,
        runtime: SessionRuntime,
        provider: Provider,
        call_log: ModelCallLog,
        secrets: tuple[str, ...],
        mode: Mode,
        owns_worktrees: bool,
        worker_lead: Callable[[], Agent],
    ) -> None:
        self.manager = manager
        self.lead = lead
        self.runtime = runtime
        self.provider = provider
        self.call_log = call_log
        self.secrets = secrets
        self.mode = mode
        self.owns_worktrees = owns_worktrees
        self.worker_lead = worker_lead
        self.pending: dict[str, PendingApproval] = {}
        self._gate = asyncio.Lock()
        self.closed = False

    @staticmethod
    async def inspect(
        workspace: Workspace, context: SessionContext, *, secrets: tuple[str, ...] = ()
    ) -> dict:
        try:
            root = next(iter(await checkouts(workspace.root)), None)
        except WorktreeError:
            root = None
        if root is None:
            return _empty([], available=False, reason="请打开 Git 工作区后使用团队。")
        folder = root / ".zhisway" / "teams"
        if not folder.exists():
            return _empty([])
        repository = str(await common_dir(workspace.root))
        store = TeamStore(root, repository)
        return _empty(
            _public(
                [_summary(team) for team in store.list() if _owned(team, context)],
                secrets,
            )
        )

    @classmethod
    async def open(
        cls,
        workspace: Workspace,
        context: SessionContext,
        providers: Sequence[ProviderConfig],
        model_index: int,
        *,
        disabled_tools: frozenset[str] = frozenset(),
        secrets: tuple[str, ...] = (),
        mode: Mode = Mode.DEFAULT,
        worktrees: Manager | None = None,
        get_disabled_tools: Callable[[], frozenset[str]] | None = None,
        notify: Callable[[], None] | None = None,
    ) -> TeamHost:
        if not 0 <= model_index < len(providers):
            raise TeamError("请先选择团队的模型。")
        config = providers[model_index]
        secrets = tuple(
            dict.fromkeys((*secrets, *(item.api_key for item in providers)))
        )
        owns_worktrees = worktrees is None
        worktrees = worktrees or await workspace.manager()
        call_log = None
        provider = None
        try:
            if await common_dir(context.operation_root) != worktrees.common:
                raise TeamError("Lead 会话的工作区与团队仓库不一致。")
            if await git(worktrees.root, "ls-files", "--", ".zhisway/teams"):
                raise TeamError("团队目录中有被 Git 跟踪的文件。")
            try:
                await git(worktrees.root, "check-ignore", "-q", "--", ".zhisway/teams/")
            except WorktreeError as error:
                raise TeamError(
                    "请先在 Git 忽略规则中加入 .zhisway/teams/。"
                ) from error
            manager = TeamManager(worktrees, notify=notify)
            permissions, instructions, _, hooks = workspace_resources(
                worktrees.root, list(providers)
            )
            if context.operation_root != worktrees.root:
                permissions = await worktree_permission(
                    permissions, context.operation_root, worktrees.root
                )
                instructions = load_instructions(context.operation_root)
                hooks = HookEngine.load(context.operation_root, secrets=secrets)
            hooks.secrets = secrets
            runtime = SessionRuntime(
                context, effective_context_window(config), instructions=instructions
            )
            runtime.tasks.enabled = False
            registry = workspace.registry.relocated(context.operation_root)
            registry.register(AgentTool(foreground_only=True))
            call_log = ModelCallLog(context.work_dir, secrets=secrets)

            def open_provider(option: ProviderConfig) -> Provider:
                return new_provider(option, call_log=call_log)

            provider = open_provider(config)
            catalog = load_subagent_catalog(context.operation_root, providers)
            profiles = ForkProfiles(providers, config, open_provider)

            def build_lead(disabled: frozenset[str]) -> Agent:
                return Agent(
                    provider,
                    registry.scoped(registry.names() - disabled),
                    runtime=runtime,
                    secrets=secrets,
                    permission_engine=permissions,
                    hooks=hooks,
                    catalog=catalog,
                    fork_profiles=profiles,
                    worktrees=worktrees,
                )

            lead = build_lead(disabled_tools)

            def worker_lead() -> Agent:
                if get_disabled_tools is None:
                    return lead
                try:
                    return build_lead(get_disabled_tools())
                except ToolSettingsError as error:
                    raise TeamError(error.message) from error

            return cls(
                manager,
                lead,
                runtime,
                provider,
                call_log,
                secrets,
                mode,
                owns_worktrees,
                worker_lead,
            )
        except BaseException:
            try:
                if provider is not None:
                    await provider.aclose()
            finally:
                if call_log is not None:
                    call_log.close()
                if owns_worktrees:
                    await worktrees.close()
            raise

    def team_scope(self, runtime: SessionRuntime) -> DesktopTeamScope:
        if (
            runtime.session.session_id != self.runtime.session.session_id
            or runtime.session.work_dir != self.runtime.session.work_dir
        ):
            raise TeamError("当前会话没有此团队的 Lead 权限。")
        return DesktopTeamScope(runtime, host=self)

    def _active(self) -> Team:
        team = self.manager.team
        if self.closed or team is None or team.status != "active":
            raise TeamError("请先创建或恢复团队。")
        return team

    def _approval(
        self,
        request: ApprovalRequest,
        member: str = "",
        followup: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        if request.respond.done():
            return
        team = self.manager.team
        if (
            self.closed
            or self.mode is Mode.PLAN
            or team is None
            or team.status != "active"
        ):
            request.respond.set_result(Outcome.DENY_ONCE)
            return
        if not member:
            member = next(
                (
                    item.name
                    for item in team.members.values()
                    if item.id == request.task_id
                ),
                "",
            )
        uid = uuid4().hex
        self.pending[uid] = PendingApproval(request, member, followup)
        request.respond.add_done_callback(lambda _: self.pending.pop(uid, None))

    def _drain_approvals(self) -> None:
        for approval in self.pending.values():
            if not approval.request.respond.done():
                approval.request.respond.set_result(Outcome.DENY_ONCE)
        self.pending.clear()

    async def _run(self, team: Team, member: Member) -> str:
        return await execute_member(
            self.manager, team, member, self.worker_lead(), self.mode, self._approval
        )

    async def set_mode(self, mode: Mode) -> None:
        """Apply the Lead's current permission mode before a desktop turn."""
        async with self._gate:
            if mode is self.mode:
                return
            self.mode = mode
            if mode is Mode.PLAN:
                self._drain_approvals()
                await self.manager.suspend_rounds()
            elif self.manager.team is not None:
                self.manager.runner = self._run
                self.manager.drive()

    def snapshot(self) -> dict:
        team = self.manager.team
        value = _empty(
            [
                _summary(item)
                for item in self.manager.store.list()
                if _owned(item, self.runtime.session)
            ]
        )
        if self.lead._catalog is not None:
            value["roles"] = [
                {
                    "name": role.name,
                    "description": role.description,
                    "source": role.source,
                }
                for role in self.lead._catalog.items()
            ]
        if team is not None:
            box = self.manager.mailbox(team)
            value.update(
                team=_summary(team),
                members=[
                    {
                        "id": item.id,
                        "name": item.name,
                        "role": item.role,
                        "status": item.status,
                        "path": item.path,
                        "branch": item.branch,
                        "plan_required": item.plan_required,
                        "plan": item.plan,
                    }
                    for item in team.members.values()
                ],
                tasks=TaskBoard(
                    self.manager.store.path(team.slug).parent / "tasks.json"
                ).list(),
                messages=[asdict(row) for row in box._read(box._path("lead"))[-100:]],
                approvals=[
                    {"id": uid, **item.view()}
                    for uid, item in self.pending.items()
                    if not item.request.respond.done()
                ],
            )
        return _public(value, self.secrets)

    async def _dispatch(self, args: dict) -> None:
        team = self._active()
        catalog = self.lead._catalog
        role = catalog.find(args["role"]) if catalog is not None else None
        if role is None:
            raise TeamError("该队员角色不可用。")
        model = _resolve_model(self.lead, None, role.model)
        profiles = self.lead._fork_profiles
        assert profiles is not None
        prompt = mask_credentials(args["prompt"], self.secrets)

        async def launch() -> None:
            await self.manager.add(
                team,
                args["name"],
                role.name,
                plan_required=args.get("plan_required", False)
                or role.plan_mode_required,
                fingerprint=role.fingerprint,
                model=model.name if model is not None else "inherit",
                source=self.runtime.session.operation_root,
                endpoint_key=endpoint_key(model or profiles.selected),
                initial=(prompt.strip()[:160], prompt),
                secrets=self.secrets,
            )

        if request := _endpoint_approval(self.lead, model, args["name"]):
            self._approval(request, args["name"], launch)
        else:
            await launch()

    async def _decide(self, uid: str, decision: str) -> None:
        item = self.pending.get(uid)
        if item is None or item.request.respond.done():
            raise TeamError("这次队员审批已经结束。")
        if decision not in ("allow", "deny"):
            raise TeamError("队员审批仅支持本次允许或拒绝。")
        if self.mode is Mode.PLAN and decision == "allow":
            raise TeamError("Plan 模式不能批准执行。")
        self.pending.pop(uid, None)
        item.request.respond.set_result(
            Outcome.ALLOW_ONCE if decision == "allow" else Outcome.DENY_ONCE
        )
        if decision == "allow" and item.followup is not None:
            await item.followup()

    async def _close_team(self, args: dict) -> dict[str, str]:
        force = args.get("force", False)
        if not isinstance(force, bool):
            raise TeamError("关闭方式无效。")
        name = args.get("name")
        team = self.manager.team
        if team is None:
            if not name:
                candidates = [
                    item
                    for item in self.manager.store.list()
                    if _owned(item, self.runtime.session)
                    and item.status in {"cleanup_pending", "paused", "closing"}
                ]
                if len(candidates) != 1:
                    raise TeamError("请选择要关闭的团队。")
                team = candidates[0]
            else:
                team = self.manager.store.get(name)
            if not _owned(team, self.runtime.session):
                raise TeamError("当前会话没有此团队的 Lead 权限。")
        elif name and team.slug != name:
            raise TeamError("请先暂停当前团队。")
        if force:
            self._drain_approvals()
        retained = await self.manager.close(team, force=force)
        self._drain_approvals()
        return retained

    async def perform(self, action: str, args: dict) -> dict:
        """Apply an explicit user action in this Lead's team."""
        async with self._gate:
            if self.closed:
                raise TeamError("团队连接已关闭。")
            if self.mode is Mode.PLAN and action not in {
                "approval",
                "pause",
                "stop_member",
            }:
                raise TeamError("Plan 模式不能修改团队或派发任务。")
            args = _public(dict(args), self.secrets)
            cleanup = None
            delivery = None
            if action == "create":
                await self.manager.create(self.runtime.session, args["name"])
                self.manager.runner = self._run
            elif action == "resume":
                await self.manager.attach(self.runtime.session, args["name"])
                self.manager.runner = self._run
            elif action == "dispatch":
                await self._dispatch(args)
            elif action == "approval":
                await self._decide(args["id"], args["decision"])
            elif action == "close":
                cleanup = await self._close_team(args)
            else:
                team = self._active()
                scope = self.team_scope(self.runtime)
                if action == "message":
                    text = args["message"]
                    delivery = self.manager.send(
                        team, "lead", args["to"], text.strip()[:160], text
                    )
                elif action == "task_create":
                    args["title"] = args.pop("subject", args.get("title", ""))
                    if "owner" in args:
                        args["assignee"] = args.pop("owner")
                    await scope.handle("team_task_create", args)
                elif action == "task_update":
                    if "owner" in args:
                        args["assignee"] = args.pop("owner")
                    await scope.handle("team_task_update", args)
                elif action == "plan_decide":
                    self.manager.decide_plan(
                        team,
                        "lead",
                        args["member"],
                        args["request_id"],
                        args["approved"],
                        args.get("feedback", ""),
                    )
                elif action == "stop_member":
                    await self.manager.kill(team, args["member"])
                elif action == "pause":
                    self._drain_approvals()
                    await self.manager.pause(team)
                else:
                    raise TeamError("未知团队操作。")
            snapshot = self.snapshot()
            if cleanup is not None:
                snapshot["cleanup"] = _public(cleanup, self.secrets)
            if delivery is not None:
                snapshot["delivery"] = _public(delivery, self.secrets)
            return snapshot

    async def shutdown(self) -> None:
        async with self._gate:
            if self.closed:
                return
            self.closed = True
            self._drain_approvals()
            try:
                if team := self.manager.team:
                    await self.manager.pause(team)
            finally:
                try:
                    await self.provider.aclose()
                finally:
                    self.call_log.close()
                    if self.owns_worktrees:
                        await self.manager.worktrees.close()
