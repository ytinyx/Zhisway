import asyncio
import json
from collections import Counter, deque
from collections.abc import Callable
from contextlib import ExitStack, aclosing, asynccontextmanager
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path
from time import monotonic
from uuid import uuid4

from ..agent.event import ModelCallTiming, Phase
from ..application.hooks import check_submission
from ..application.resume import ResumeError
from ..application.session import (
    BindingUnavailable,
    SharedSession,
    archive_usage,
    open_session,
)
from ..application.workspace import Workspace
from ..command import parse_command
from ..compact.compact import CompactEvent, TriggerKind
from ..compact.state import SessionContext
from ..compact.summary_prompt import SUMMARY_BRIDGE_TEXT, SummaryMessage
from ..compact.token import usage_anchor
from ..config import Config, ProviderConfig
from ..llm import Message, ProviderError, Usage, mask_credentials
from ..llm.call_log import observe_model_calls
from ..mcp.config import Config as McpConfig
from ..mcp.manager import server_secrets
from ..permission import Mode, Outcome, parse_mode
from ..session import Origin, Record, list_sessions, load_session
from ..session.list import SIDE_CHAT_MARKER, session_info
from ..session.manage import SessionBusy, cleanup_deleted, remove_session
from ..session.presentation import SessionPresentation, presentation_lock
from ..session.usage_metrics import ModelUsageSnapshot, TurnUsageMetrics
from ..session.writer import archive_path
from ..subagent.definition import Role
from ..subagent.runner import ChildRunner, effective_mode
from ..subagent.scope import scoped_registry
from ..subagent.tasks import TaskRun
from ..teams.member import endpoint_key
from ..teams.models import TeamError
from ..tool.file_history import HistoryError
from ..worktree.manager import Manager
from ..worktree.models import WorktreeError
from ..worktree.session import Selection
from .conversation_stats import CompactUsageProvider, conversation_stats
from .file_rewind import (
    FileRewindError,
    FileRewindPreview,
    file_rewind_scope,
    history_error,
    saved_checkpoints,
)
from .mcp_settings import McpSettings
from .model_capabilities import (
    ReasoningCapability,
    known_capability,
    official_format,
    reasoning_fields,
)
from .model_providers import ModelProviders
from .run_changes import ObservedWrite, RunChanges
from .run_trace import RunTrace
from .runs import Approval, Run, TextRedactor
from .side_chats import (
    SideChat,
    request_hash,
    seed_session,
    side_chats,
    snapshot_messages,
)
from .skill_settings import SkillSettings, build_skill_service
from .subagents import load_subagent_catalog
from .team_host import TeamHost
from .team_requests import BindTeam, DesktopTeamRequest
from .tool_settings import ToolSettings
from .turn_connectors import run_with_connectors
from .workspace_files import InvalidFileDirectory, list_workspace_files


@dataclass
class RequestError(Exception):
    status: int
    code: str
    message: str


@dataclass(frozen=True)
class ModelOption:
    key: str
    provider: str
    config: ProviderConfig
    capability: ReasoningCapability | None = None


def public(value, secrets: tuple[str, ...]):
    if isinstance(value, str):
        return mask_credentials(value, secrets)
    if isinstance(value, dict):
        return {key: public(item, secrets) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [public(item, secrets) for item in value]
    return value


def compact_detail(event: CompactEvent, secrets: tuple[str, ...]) -> dict:
    return {
        **asdict(event),
        "trigger": event.trigger.value,
        "error": mask_credentials(event.error, secrets),
    }


def history_items(messages: list[Message], secrets: tuple[str, ...]) -> list[dict]:
    history = []
    summary = messages[0] if messages and isinstance(messages[0], SummaryMessage) else None
    for index, message in enumerate(messages):
        item = public(
            {
                "role": message.role,
                "content": message.content,
                "tool_calls": [asdict(call) for call in message.tool_calls],
                "tool_results": [asdict(result) for result in message.tool_results],
            },
            secrets,
        )
        if isinstance(message, SummaryMessage):
            item["kind"] = "compact_summary"
        elif (
            index == 1
            and summary is not None
            and summary.has_bridge
            and message == Message("assistant", SUMMARY_BRIDGE_TEXT)
        ):
            item["kind"] = "compact_bridge"
        history.append(item)
    return history


class DesktopService:
    def __init__(
        self, *, catalog: ModelProviders | None = None, profile_dir: Path | None = None
    ) -> None:
        self.id = uuid4().hex
        self.catalog = catalog if catalog is not None else ModelProviders()
        self.tool_settings = ToolSettings(profile_dir)
        self.mcp_settings = McpSettings(profile_dir)
        self.skill_settings = SkillSettings()
        self.workspaces: dict[str, Workspace] = {}
        self.paths: dict[Path, str] = {}
        self.drafts: dict[tuple[str, str], tuple[SessionContext, Workspace]] = {}
        self.creates: dict[tuple[str, str], str] = {}
        self.requests: dict[tuple[str, str, str], tuple[tuple, str]] = {}
        self.runs: dict[str, Run] = {}
        self.current: tuple[tuple[str, str], SharedSession] | None = None
        self.active: Run | None = None
        self._side_current: tuple[tuple[str, str], SharedSession] | None = None
        self._side_active: Run | None = None
        self._session_transition = asyncio.Lock()
        self._mutation_locks: dict[str, asyncio.Lock] = {}
        self.deleting: set[tuple[str, str]] = set()
        self.closing = False
        self.file_rewind_lock = asyncio.Lock()
        self.team_lock = asyncio.Lock()
        self.team_host: TeamHost | None = None
        self.team_owner: tuple[str, str] | None = None
        self.file_rewind_previews: dict[str, FileRewindPreview] = {}
        self.redactions: dict[str, set[str]] = {}

    def _currents(self) -> tuple[tuple[tuple[str, str], SharedSession], ...]:
        return tuple(item for item in (self.current, self._side_current) if item)

    def _session_at(self, key: tuple[str, str]) -> SharedSession | None:
        return next((session for owner, session in self._currents() if owner == key), None)

    def _workspace_manager(self, wid: str) -> Manager | None:
        return next(
            (
                session.manager
                for (owner, _), session in self._currents()
                if owner == wid and session.manager is not None
            ),
            None,
        )

    async def _close_session(self, session: SharedSession, *, mode: Mode | None = None) -> None:
        manager = session.manager
        if manager is not None and any(
            peer is not session and peer.manager is manager for _, peer in self._currents()
        ):
            if session.tree is not None:
                await manager.release(session.tree.name)
            session.manager = session.tree = None
        await session.close(mode=mode)

    async def _open_worktrees(self, run: Run, session: SharedSession, workspace: Workspace) -> Manager:
        async with self._session_transition:
            if session.manager is None:
                manager = self._workspace_manager(run.workspace_id)
                session.manager = manager or await workspace.manager()
            return session.manager

    def secrets(self, workspace_id: str) -> tuple[str, ...]:
        return tuple(self.catalog.secrets.union(self.redactions.get(workspace_id, ())))

    def workspace(self, workspace_id: str) -> Workspace:
        try:
            return self.workspaces[workspace_id]
        except KeyError:
            raise RequestError(404, "workspace", "工作区不存在。") from None

    def list_skills(self, workspace_id: str) -> dict:
        workspace = self.workspace(workspace_id)
        registry = workspace.registry
        root = Path(workspace.binding) if workspace.binding else workspace.root
        registry = registry.scoped(registry.names() - self.tool_settings.disabled())
        return public(
            self.skill_settings.list(root, registry), self.secrets(workspace_id)
        )

    def list_subagents(self, workspace_id: str) -> list[dict]:
        workspace = self.workspace(workspace_id)
        root = Path(workspace.binding) if workspace.binding else workspace.root
        options, _ = self.model_options(workspace)
        catalog = load_subagent_catalog(root, [option.config for option in options])
        secrets = self.secrets(workspace_id)
        return [
            {
                "name": role.name,
                "description": mask_credentials(role.description, secrets),
                "source": role.source,
            }
            for role in catalog.items()
        ]

    def _lead(self, wid: str, sid: str) -> tuple[Workspace, SessionContext]:
        workspace = self.workspace(wid)
        context = self.context(wid, sid)
        if self._side_chat(context) is not None:
            raise RequestError(409, "side_chat_role", "请在主对话中使用团队。")
        try:
            presentation = SessionPresentation.load(context)
            info = session_info(context, presentation)
        except (OSError, RuntimeError, ValueError):
            info = None
        if info is None or info.archived:
            raise RequestError(409, "team_lead", "请先打开一个已保存且未归档的对话。")
        if self.current is not None and self.current[0] == (wid, sid):
            context = self.current[1].runtime.session
        return workspace, context

    def _team_error(self, wid: str, error: Exception) -> RequestError:
        message = (
            mask_credentials(str(error), self.secrets(wid))
            if isinstance(error, (TeamError, WorktreeError))
            else "无法读取或更新团队，请检查工作区后重试。"
        )
        return RequestError(409, "team_state", message)

    async def team_view(self, wid: str, sid: str) -> dict:
        try:
            if self.team_host is not None and self.team_owner == (wid, sid):
                self.context(wid, sid)
                return self.team_host.snapshot()
            workspace, context = self._lead(wid, sid)
            snapshot = await TeamHost.inspect(workspace, context, secrets=self.secrets(wid))
            if self.team_owner is not None and self.team_owner != (wid, sid):
                snapshot.update(available=False, reason="桌面正在管理另一个会话的团队。请先暂停该团队。")
            return snapshot
        except (TeamError, WorktreeError, OSError, ValueError) as error:
            raise self._team_error(wid, error) from None

    async def wake_team(
        self, wid: str, sid: str, make_request: Callable[[str], object], *, allow_start: bool
    ) -> dict:
        self.workspace(wid)
        async with self.team_lock:
            host = self.team_host
            if host is None or self.team_owner != (wid, sid):
                return {"session": None, "approvals": 0}
            approvals = sum(
                not approval.request.respond.done() for approval in host.pending.values()
            )
            idle = {"session": None, "approvals": approvals}
            if (
                not allow_start
                or self.active is not None
                or self.closing
                or self.deleting
                or self.file_rewind_lock.locked()
                or approvals
            ):
                return idle
            team = host.manager.team
            if team is None or team.status != "active":
                return idle
            try:
                messages = host.manager.mailbox(team).unread("lead")
                previous = team.attempted.copy()
                fresh = [item for item in messages if item.id not in previous]
                if not fresh:
                    return idle
                names = {member.id: member.name for member in team.members.values()}
                senders = "、".join(dict.fromkeys(names.get(item.sender, item.sender) for item in fresh))
                team.attempted = [item.id for item in messages]
                try:
                    host.manager.store.save(team)
                    self.start(wid, sid, make_request(f"团队更新 · {senders}"), origin="team")
                except Exception:
                    team.attempted = previous
                    host.manager.store.save(team)
                    raise
                return {"session": self.session(wid, sid), "approvals": approvals}
            except (TeamError, WorktreeError, OSError, ValueError) as error:
                raise self._team_error(wid, error) from None

    async def create_team_for_turn(
        self, run: Run, workspace: Workspace, session: SharedSession, name: str
    ) -> TeamHost:
        async with self.team_lock:
            if run is not self.active or run.cancel.is_set() or run.mode is Mode.PLAN:
                raise TeamError("当前回合无法建立团队。")
            if self._side_active is not None:
                raise TeamError("请等待侧边回复结束后再建立团队。")
            if self.team_host is not None:
                raise TeamError("当前会话已接管一个团队。")
            if not session.runtime.saved:
                raise TeamError("当前对话无法保存，请先修复会话存档再建立团队。")
            context = session.runtime.session
            host = await TeamHost.open(
                workspace,
                context,
                workspace.providers,
                run.model,
                disabled_tools=self.tool_settings.disabled(),
                get_disabled_tools=self.tool_settings.disabled,
                secrets=self.secrets(run.workspace_id),
                worktrees=session.manager,
                mode=run.mode,
            )
            try:
                await host.perform("create", {"name": name})
            except BaseException:
                await host.shutdown()
                raise
            self.team_host, self.team_owner = host, (run.workspace_id, run.session_id)
            return host

    async def _release_team(self) -> None:
        host = self.team_host
        owner = self.team_owner
        self.team_host = self.team_owner = None
        if host is not None:
            try:
                await host.shutdown()
            finally:
                if self.current is not None and self.current[0] == owner:
                    tasks = self.current[1].runtime.tasks
                    tasks.other_running = lambda: 0
                    tasks.capacity_available = lambda: None

    async def team_action(self, wid: str, sid: str, request: DesktopTeamRequest) -> dict:
        action = request.action
        key = wid, sid
        args = request.model_dump(exclude={"action", "mode", "model_key"}, exclude_none=True)
        async with self.team_lock:
            workspace, context = self._lead(wid, sid)
            if self.closing or self.file_rewind_lock.locked() or self.deleting:
                raise RequestError(409, "team_busy", "请等待当前操作结束。")
            if self.team_owner is not None and self.team_owner != key:
                raise RequestError(409, "team_owner", "请回到接管当前团队的 Lead 会话。")
            if (self.active or self._side_active) and isinstance(request, BindTeam):
                raise RequestError(409, "team_busy", "请等待当前对话结束后再接管团队。")
            if self.active and action in {"pause", "close"}:
                raise RequestError(409, "team_busy", "请等待当前对话结束后再暂停或关闭团队。")
            lead_plan = bool(self.active and self.active.mode is Mode.PLAN)
            plan = request.mode == "plan" or lead_plan
            if plan and action not in {"pause", "stop_member"} and not (
                action == "approval" and args.get("decision") == "deny"
            ):
                raise RequestError(409, "team_plan", "计划模式下暂停团队派发和变更。")
            host = self.team_host
            opened = False
            try:
                if isinstance(request, BindTeam) and host is not None:
                    raise TeamError("当前会话已接管一个团队。")
                if host is None and (isinstance(request, BindTeam) or action == "close"):
                    options, default = self.model_options(workspace)
                    model_key = request.model_key if isinstance(request, BindTeam) else None
                    index = (default if default is not None else 0) if model_key is None else next(
                        (i for i, option in enumerate(options) if option.key == model_key), -1
                    )
                    if not 0 <= index < len(options):
                        raise TeamError("请先配置并选择团队模型。")
                    current = self.current[1] if self.current and self.current[0] == key else None
                    if current is None and Selection.load(context) is not None:
                        raise TeamError("请先在该工作树会话中完成一轮对话。")
                    host = await TeamHost.open(
                        workspace,
                        context,
                        [option.config for option in options],
                        index,
                        disabled_tools=self.tool_settings.disabled(),
                        get_disabled_tools=self.tool_settings.disabled,
                        secrets=self.secrets(wid),
                        worktrees=current.manager if current else None,
                    )
                    opened = True
                if host is None:
                    raise TeamError("请先创建或恢复团队。")
                if not plan:
                    await host.set_mode(Mode.DEFAULT)
                snapshot = await host.perform(action, args)
                if action in {"pause", "close"}:
                    if opened:
                        await host.shutdown()
                    else:
                        await self._release_team()
                elif opened:
                    self.team_host, self.team_owner = host, key
                return snapshot
            except (TeamError, WorktreeError, OSError, ValueError) as error:
                if opened and host is not None:
                    await host.shutdown()
                raise self._team_error(wid, error) from None

    def preview_skill(self, workspace_id: str, filename: str, data: bytes) -> dict:
        root = self.workspace(workspace_id).root
        return public(
            self.skill_settings.preview(root, filename, data),
            self.secrets(workspace_id),
        )

    def install_skill(self, workspace_id: str, preview_id: str) -> dict:
        root = self.workspace(workspace_id).root
        result = self.skill_settings.install(root, preview_id)
        return public(result, self.secrets(workspace_id))

    def model_options(
        self, workspace: Workspace
    ) -> tuple[list[ModelOption], int | None]:
        counts: Counter[str] = Counter()
        options = []
        for provider in workspace.providers:
            identity = json.dumps(
                (provider.protocol, provider.base_url, provider.model, provider.name)
            )
            identity = sha256(identity.encode()).hexdigest()
            counts[identity] += 1
            capability = known_capability(
                provider.protocol, provider.base_url, provider.model
            )
            format = official_format(provider.protocol, provider.base_url)
            options.append(
                ModelOption(
                    f"workspace:{identity}:{counts[identity]}",
                    provider.name,
                    replace(provider, reasoning_format=format) if format else provider,
                    capability,
                )
            )

        if self.catalog.error:
            return options, None
        default_index = None
        default = self.catalog.data.default_model
        for provider in self.catalog.data.providers:
            for model in provider.models:
                if (
                    default
                    and default.provider_id == provider.id
                    and default.model == model.model
                ):
                    default_index = len(options)
                options.append(
                    ModelOption(
                        f"desktop:{provider.id}:{sha256(model.model.encode()).hexdigest()}",
                        provider.name,
                        provider.config_for(model),
                        provider.capability_for(model),
                    )
                )
        return options, default_index

    def workspace_info(self, workspace_id: str) -> dict:
        workspace = self.workspace(workspace_id)
        options, default_index = self.model_options(workspace)
        secrets = self.secrets(workspace_id)
        info = public(
            {
                "path": str(workspace.root),
                "name": workspace.root.name or str(workspace.root),
                "selected_path": str(workspace.path),
                "operation_path": workspace.binding or str(workspace.root),
                "config_error": workspace.config_error,
                "mode": str(Mode.DEFAULT),
            },
            secrets,
        )
        info["id"] = workspace_id
        info["models"] = [
            {
                "id": index,
                "key": option.key,
                "provider": mask_credentials(option.provider, secrets),
                "name": mask_credentials(option.config.name, secrets),
                "model": mask_credentials(option.config.model, secrets),
                "reasoning": bool(option.capability and option.capability.levels),
                **reasoning_fields(option.capability),
            }
            for index, option in enumerate(options)
        ]
        info["default_model_id"] = default_index
        return info

    async def _resolve_workspace(self, path: str) -> Workspace:
        try:
            workspace = Workspace.open(Path(path))
            workspace_id = self.paths.get(workspace.root)
            manager = self._workspace_manager(workspace_id) if workspace_id else None
            if workspace.binding and manager:
                tree = workspace.selected_tree(manager)
                await manager.validate(tree)
                workspace.binding = str(tree.path)
            else:
                await workspace.validate_binding()
        except (OSError, ValueError, WorktreeError) as exc:
            message = (
                str(exc)
                if isinstance(exc, (ValueError, WorktreeError))
                else "无法打开所选目录。"
            )
            raise RequestError(400, "path", message) from None
        return workspace

    async def preview_workspace(self, path: str) -> dict:
        workspace = await self._resolve_workspace(path)
        return {"path": str(workspace.root)}

    async def register(self, path: str, *, expected_root: str | None = None) -> dict:
        workspace = await self._resolve_workspace(path)
        if expected_root is not None and workspace.root != Path(expected_root):
            raise RequestError(
                409, "workspace_changed", "所选文件夹已变化，请重新选择。"
            )
        await asyncio.to_thread(cleanup_deleted, workspace.root)
        workspace_id = self.paths.setdefault(workspace.root, uuid4().hex)
        self.workspaces[workspace_id] = workspace
        self.redactions.setdefault(workspace_id, set()).update(
            provider.api_key for provider in workspace.providers
        )
        return self.workspace_info(workspace_id)

    async def workspace_files(self, wid: str, directory: str) -> dict:
        workspace = self.workspace(wid)
        try:
            return await asyncio.to_thread(
                list_workspace_files, workspace.root, directory, self.secrets(wid)
            )
        except (InvalidFileDirectory, RuntimeError):
            raise RequestError(400, "file_directory", "无法浏览此目录。") from None
        except (FileNotFoundError, NotADirectoryError):
            raise RequestError(
                404, "file_directory_missing", "目录不存在或已移除。"
            ) from None
        except OSError:
            raise RequestError(
                403, "file_directory_unavailable", "无法读取此目录。"
            ) from None

    async def sessions(self, wid: str, *, archived: bool = False) -> list[dict]:
        workspace = self.workspace(wid)
        items = [
            asdict(item)
            for item in await asyncio.to_thread(
                list_sessions, workspace.root, archived=archived
            )
        ]
        if (
            not archived
            and self.current
            and self.current[0][0] == wid
            and not self.current[1].runtime.saved
            and not (
                self.current[1].runtime.session.session_dir / SIDE_CHAT_MARKER
            ).exists()
        ):
            session = self.current[1]
            sid = self.current[0][1]
            messages = session.conversation.messages()
            if messages and not any(item["session_id"] == sid for item in items):
                items.insert(
                    0,
                    {
                        "session_id": sid,
                        "title": messages[0].content[:50],
                        "model": session.providers[-1][1].model,
                        "modified_at": 0,
                        "size_bytes": 0,
                        "saved": False,
                        "archived": False,
                    },
                )
        return public(items, self.secrets(wid))

    def create(self, wid: str, request_id: str) -> dict:
        workspace = self.workspace(wid)
        key = wid, request_id
        if key not in self.creates:
            context = SessionContext.create(workspace.root)
            self.creates[key] = context.session_id
            self.drafts[wid, context.session_id] = context, workspace
        return {"id": self.creates[key]}

    def _side_chat(self, context: SessionContext) -> SideChat | None:
        try:
            return SideChat.load(context)
        except (OSError, RuntimeError):
            raise RequestError(
                409, "side_chat_state", "无法读取侧边聊天的关联记录。"
            ) from None

    @staticmethod
    def _side_model(side: SideChat, options: list[ModelOption]) -> int:
        return next(
            (
                index
                for index, option in enumerate(options)
                if option.key == side.model_key and endpoint_key(option.config) == side.endpoint
            ),
            -1,
        )

    def _side_details(
        self, sid: str, side: SideChat, title: str, options: list[ModelOption]
    ) -> dict:
        return {
            "id": sid,
            "title": title,
            "role": side.role,
            "model_id": self._side_model(side, options),
            "model_key": side.model_key,
        }

    def side_chats(self, wid: str, sid: str) -> list[dict]:
        parent = self.context(wid, sid)
        options, _ = self.model_options(self.workspace(wid))
        rows = [
            self._side_details(context.session_id, side, title, options)
            for context, side, title in side_chats(parent.work_dir, sid)
        ]
        return public(
            sorted(rows, key=lambda row: row["id"], reverse=True), self.secrets(wid)
        )

    async def create_side_chat(self, wid: str, sid: str, request) -> dict:
        parent = self.context(wid, sid)
        if self._side_chat(parent) is not None:
            raise RequestError(409, "side_chat_parent", "请从主对话创建侧边聊天。")
        if self.file_rewind_lock.locked() or self.closing or self.deleting:
            raise RequestError(409, "busy", "请等待当前操作结束后再创建侧边聊天。")

        async with self.file_rewind_lock:
            key = wid, sid
            current = self._session_at(key)
            if current is not None and not current.runtime.saved:
                raise RequestError(409, "unsaved", "该会话有未保存内容。")
            if (
                self.active is not None
                and (self.active.workspace_id, self.active.session_id) == key
                and (current is None or not archive_path(parent).exists())
            ):
                raise RequestError(409, "busy", "请等待主对话打开后再创建侧边聊天。")
            # The conversation only publishes committed messages, apart from each run's staging state.
            source = current.conversation.messages() if current else None
            return await self._create_side_chat(wid, parent, request, source)

    async def _create_side_chat(
        self, wid: str, parent: SessionContext, request, source: list[Message] | None
    ) -> dict:
        workspace = self.workspace(wid)
        options, _ = self.model_options(workspace)
        index = next(
            (index for index, option in enumerate(options) if option.key == request.model_key),
            -1,
        ) if request.model_key else request.model_id
        if not 0 <= index < len(options):
            raise RequestError(400, "model", "请先选择可用模型。")
        option = options[index]
        secrets = self.secrets(wid)
        requested_title = " ".join(mask_credentials(request.title, secrets).split())[:75]
        sid = parent.session_id
        digest = request_hash(request.request_id)
        existing = await asyncio.to_thread(lambda: list(side_chats(parent.work_dir, sid)))
        for context, side, title in existing:
            if side.request_hash != digest:
                continue
            if (side.role, side.model_key, side.requested_title) != (
                request.role, option.key, requested_title
            ):
                raise RequestError(
                    409, "request_conflict", "同一请求编号的内容已变化。"
                )
            return self._side_details(context.session_id, side, title, options)

        try:
            if SessionPresentation.load(parent).archived:
                raise RequestError(409, "archived", "请先恢复已归档的会话。")
            key = wid, sid
            draft = self.drafts.get(key)
            selection = Selection.load(parent)
            if selection is None and draft is not None and draft[1].binding:
                selection = await self._side_draft_selection(wid, parent, draft[1])
            root = Path(selection.path) if selection else parent.work_dir
            role = self._side_role(root, options, request.role) if request.role else None
            if draft is not None and not archive_path(parent).exists():
                if selection is not None:
                    selection.save(parent)
                await seed_session(parent, Record("session_seed"), secrets)
            if source is None:
                source = (await asyncio.to_thread(load_session, parent)).messages
            branch = SessionContext.create(parent.work_dir)
            label = f"侧边聊天 · {role.name}" if role is not None else "侧边聊天"
            title = requested_title or f"{label} · {branch.session_id[-4:]}"
            side = SideChat(
                parent_id=sid,
                request_hash=digest,
                role=role.name if role else None,
                role_fingerprint=role.fingerprint if role else None,
                model_key=option.key,
                endpoint=endpoint_key(option.config),
                requested_title=requested_title,
            )
            try:
                side.save(branch)
                if selection is not None:
                    selection.save(branch)
                messages = await asyncio.to_thread(
                    snapshot_messages, source, parent, branch, secrets
                )
                await seed_session(
                    branch,
                    Record(
                        "session_seed",
                        label=title,
                        model=option.config.model,
                        messages=messages,
                    ),
                    secrets,
                )
            except BaseException:
                try:
                    await asyncio.to_thread(remove_session, branch, allow_empty=True)
                except (OSError, RuntimeError, ValueError):
                    pass
                raise
        except (OSError, RuntimeError, ValueError, WorktreeError):
            raise RequestError(409, "side_chat_state", "无法保存侧边聊天。") from None
        return self._side_details(branch.session_id, side, title, options)

    async def _side_draft_selection(
        self, wid: str, parent: SessionContext, workspace: Workspace
    ) -> Selection:
        async with self._session_transition:
            manager = self._workspace_manager(wid)
            if manager is not None:
                return await Selection.capture(
                    manager, parent, workspace.selected_tree(manager), parent.work_dir
                )
            manager = await workspace.manager()
            try:
                return await Selection.capture(
                    manager, parent, workspace.selected_tree(manager), parent.work_dir
                )
            finally:
                await manager.close()

    @staticmethod
    def _side_role(
        root: Path,
        options: list[ModelOption],
        role_name: str,
        fingerprint: str | None = None,
    ) -> Role:
        role = load_subagent_catalog(root, [option.config for option in options]).find(
            role_name
        )
        if role is None or (fingerprint is not None and role.fingerprint != fingerprint):
            raise RequestError(409, "side_chat_role", "角色已更改或不可用，请检查角色定义。")
        if role.isolation:
            raise RequestError(409, "side_chat_role", "此角色需要独立工作树，请使用单次派发。")
        return role

    def context(self, wid: str, sid: str) -> SessionContext:
        workspace = self.workspace(wid)
        if (wid, sid) in self.deleting:
            raise RequestError(409, "busy", "正在删除该会话。")
        if (draft := self.drafts.get((wid, sid))) is not None:
            return draft[0]
        try:
            context = SessionContext.open(workspace.root, sid)
            if (context.session_dir / "team-member").exists():
                raise FileNotFoundError
            return context
        except (ValueError, OSError, RuntimeError):
            raise RequestError(404, "session", "会话不存在。") from None

    def latest(self, wid: str, sid: str) -> Run | None:
        return next(
            (
                run
                for run in reversed(self.runs.values())
                if (run.workspace_id, run.session_id) == (wid, sid)
            ),
            None,
        )

    def session(self, wid: str, sid: str) -> dict:
        context = self.context(wid, sid)
        try:
            loaded = load_session(context)
        except FileNotFoundError:
            if (wid, sid) not in self.drafts:
                raise RequestError(404, "session", "会话存档不存在。") from None
            loaded = None
        try:
            presentation = SessionPresentation.load(context)
        except (OSError, RuntimeError):
            raise RequestError(
                409, "session_state", "无法读取会话标题和归档状态。"
            ) from None
        secrets = self.secrets(wid)
        run = self.latest(wid, sid)
        activity_run_id = run.id if run else None
        current = self._session_at((wid, sid))
        if run and run.status == "finished" and run.saved and not current:
            run = None
        try:
            binding = Selection.load(context)
            directory = binding.path if binding else str(context.work_dir)
        except WorktreeError:
            directory = ""
        return public(
            {
                "id": sid,
                "title": presentation.title or (loaded.title if loaded else None),
                "archived": presentation.archived,
                "model": loaded.model if loaded else None,
                "stats": conversation_stats(loaded),
                "operation_path": directory,
                "saved": current.runtime.saved if current else bool(loaded),
                "history": run.history
                if run
                else history_items(
                    current.conversation.messages()
                    if current
                    else loaded.messages
                    if loaded
                    else [],
                    secrets,
                ),
                "run": run.snapshot() if run else None,
                "activity_run_id": activity_run_id,
            },
            secrets,
        )

    def check_session_idle(self, wid: str, sid: str) -> None:
        if self.file_rewind_lock.locked():
            raise RequestError(409, "busy", "正在处理文件回退。")
        if any(
            run is not None and (run.workspace_id, run.session_id) == (wid, sid)
            for run in (self.active, self._side_active)
        ):
            raise RequestError(409, "busy", "请等待该会话的回合结束。")
        current = self._session_at((wid, sid))
        if current and not current.runtime.saved and current.conversation.messages():
            raise RequestError(409, "unsaved", "该会话有未保存内容。")

    @asynccontextmanager
    async def file_rewind_operation(self, wid: str, sid: str):
        context = self.context(wid, sid)
        if (
            self.active
            or self._side_active
            or self.closing
            or self.deleting
            or self.file_rewind_lock.locked()
        ):
            raise RequestError(409, "busy", "请等待当前操作结束后再回退文件。")
        current = self._session_at((wid, sid))
        peers = [
            session for (owner, _), session in self._currents() if wid == owner
        ]
        peer = next((session for session in peers if session.manager is not None), None)
        if current and not current.runtime.saved:
            raise RequestError(409, "unsaved", "该会话有未保存内容。")
        if any(
            not task.readonly and (task.status == "running" or task.settling)
            for session in peers
            for task in session.runtime.tasks.list()
        ):
            raise RequestError(409, "busy", "请等待后台写入任务结束后再回退文件。")
        async with self.file_rewind_lock:
            try:
                yield context, current, peer
            except FileRewindError as error:
                raise RequestError(error.status, error.code, error.message) from None
            except HistoryError as error:
                failure = history_error(error)
                raise RequestError(
                    failure.status, failure.code, failure.message
                ) from None
            except WorktreeError:
                raise RequestError(
                    409, "file_rewind", "无法验证该会话的工作树。"
                ) from None
            except (OSError, RuntimeError, ValueError, TypeError, KeyError):
                raise RequestError(
                    409, "file_rewind", "无法读取会话存档或完成文件回退。"
                ) from None

    async def file_checkpoints(self, wid: str, sid: str) -> list[dict]:
        async with self.file_rewind_operation(wid, sid) as (context, _, _):
            archive = await asyncio.to_thread(saved_checkpoints, context)
            return public(
                [
                    {
                        "id": item.identifier,
                        "label": item.label,
                        "timestamp": item.timestamp,
                    }
                    for item in reversed(archive.checkpoints)
                ],
                self.secrets(wid),
            )

    async def preview_file_rewind(
        self, wid: str, sid: str, checkpoint_id: str, mode: Mode
    ) -> dict:
        if mode is Mode.PLAN:
            raise RequestError(403, "permissions", "计划模式下不能回退文件。")
        async with self.file_rewind_operation(wid, sid) as (context, current, peer):
            secrets = self.secrets(wid)
            async with file_rewind_scope(
                self.workspace(wid), context, current, peer, secrets
            ) as scope:
                checkpoint = scope.checkpoint(checkpoint_id)
                plan, asks = await scope.plan(checkpoint, mode)
                now = monotonic()
                for token, old_preview in tuple(self.file_rewind_previews.items()):
                    if old_preview.expires_at <= now:
                        del self.file_rewind_previews[token]
                if len(self.file_rewind_previews) >= 64:
                    del self.file_rewind_previews[next(iter(self.file_rewind_previews))]
                preview_id = uuid4().hex
                self.file_rewind_previews[preview_id] = FileRewindPreview(
                    (wid, sid),
                    checkpoint,
                    mode,
                    scope.history.session,
                    plan,
                    asks,
                    now + 300,
                )
                return {
                    "preview_id": preview_id,
                    "checkpoint_id": checkpoint_id,
                    "changes": public(
                        [
                            {
                                "path": change.path,
                                "action": (
                                    "remove" if change.after is None else "restore"
                                ),
                            }
                            for change in plan.changes
                        ],
                        secrets,
                    ),
                }

    async def confirm_file_rewind(
        self, wid: str, sid: str, preview_id: str, mode: Mode
    ) -> dict:
        if mode is Mode.PLAN:
            raise RequestError(403, "permissions", "计划模式下不能回退文件。")
        task = asyncio.create_task(self._commit_file_rewind(wid, sid, preview_id, mode))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise

    async def _commit_file_rewind(
        self, wid: str, sid: str, preview_id: str, mode: Mode
    ) -> dict:
        async with self.file_rewind_operation(wid, sid) as (context, current, peer):
            preview = self.file_rewind_previews.get(preview_id)
            if preview is None or not preview.matches((wid, sid), mode):
                raise RequestError(
                    409, "file_rewind_preview", "当前回退预览已失效，请重新预览。"
                )
            del self.file_rewind_previews[preview_id]
            secrets = self.secrets(wid)
            async with file_rewind_scope(
                self.workspace(wid), context, current, peer, secrets
            ) as scope:
                checkpoint = scope.checkpoint(preview.checkpoint.identifier)
                plan, asks = await scope.plan(checkpoint, mode)
                if (
                    scope.history.session != preview.context
                    or checkpoint.file_head != preview.checkpoint.file_head
                    or plan != preview.plan
                    or not asks.issubset(preview.asks)
                    or not preview.matches((wid, sid), mode)
                ):
                    raise RequestError(
                        409, "file_rewind_preview", "文件状态或权限已变化，请重新预览。"
                    )
                if plan.changes:
                    await scope.commit(preview, current)
                    for (owner, _), session in self._currents():
                        if (
                            owner == wid
                            and session is not current
                            and session.runtime.session.operation_root == scope.history.root
                        ):
                            session.registry.invalidate_file_reads()
                    for run in self.runs.values():
                        if (run.workspace_id, run.session_id) == (wid, sid):
                            run.changes = RunChanges(run.id)
                return {
                    "checkpoint_id": checkpoint.identifier,
                    "paths": public([change.path for change in plan.changes], secrets),
                }

    def update_session(
        self,
        wid: str,
        sid: str,
        *,
        title: str | None = None,
        archived: bool | None = None,
    ) -> dict:
        context = self.context(wid, sid)
        if archived is not None:
            if archived and self.team_owner == (wid, sid):
                raise RequestError(409, "team_owner", "请先暂停该会话的团队。")
            self.check_session_idle(wid, sid)
        secrets = self.secrets(wid)
        try:
            lock = presentation_lock(context)
            if lock is None:
                raise SessionBusy
            try:
                details = SessionPresentation.load(context)
                row = session_info(context, details)
                if row is None:
                    raise FileNotFoundError
                updated = (
                    replace(
                        details, title=mask_credentials(title, secrets)[:120].rstrip()
                    )
                    if title is not None
                    else replace(details, archived=archived)
                )
                if updated != details:
                    updated.save(context)
            finally:
                lock.close()
        except FileNotFoundError:
            raise RequestError(404, "session", "会话存档不存在。") from None
        except SessionBusy:
            raise RequestError(409, "busy", "该会话正在进行其他操作。") from None
        except (OSError, RuntimeError):
            raise RequestError(409, "session_state", "会话更新失败。") from None
        return public(
            asdict(
                replace(
                    row, title=updated.title or row.title, archived=updated.archived
                )
            ),
            secrets,
        )

    async def delete_session(self, wid: str, sid: str) -> dict:
        context = self.context(wid, sid)
        key = wid, sid
        side = self._side_chat(context) is not None
        async with self.team_lock:
            if self.team_owner == key:
                raise RequestError(409, "team_owner", "请先关闭该会话的团队。")
            if key in self.deleting:
                raise RequestError(409, "busy", "正在删除该会话。")
            self.check_session_idle(wid, sid)
            if any(
                (root / ".zhisway" / "teams").is_dir()
                for root in (context.work_dir, *context.work_dir.parents)
            ):
                try:
                    snapshot = await TeamHost.inspect(
                        self.workspace(wid), context, secrets=self.secrets(wid)
                    )
                except (TeamError, WorktreeError, OSError, ValueError) as error:
                    raise self._team_error(wid, error) from None
                if snapshot["teams"]:
                    raise RequestError(409, "team_owner", "请先关闭该会话的团队。")
                # The asynchronous team inspection can overlap a new branch request.
                self.check_session_idle(wid, sid)
            if next(side_chats(context.work_dir, sid), None) is not None:
                raise RequestError(409, "side_chats", "请先删除此对话的侧边聊天。")
            # Another turn in this lane may be releasing the current session.
            if self._session_at(key) and (self._side_active if side else self.active):
                raise RequestError(409, "busy", "请等待当前回合结束。")
            is_draft = key in self.drafts
            self.deleting.add(key)
        lock = None
        try:
            on_disk = context.session_dir.exists()
            if on_disk:
                lock = presentation_lock(context)
                if lock is None:
                    raise SessionBusy("该会话正在进行其他操作。")
            elif not is_draft:
                raise FileNotFoundError
            async with self._session_transition:
                if current := self._session_at(key):
                    if side:
                        self._side_current = None
                    else:
                        self.current = None
                    await self._close_session(current)
            if on_disk:
                await asyncio.to_thread(remove_session, context, allow_empty=is_draft)
            self.drafts.pop(key, None)
            for create_key, identifier in tuple(self.creates.items()):
                if create_key[0] == wid and identifier == sid:
                    del self.creates[create_key]
            for request_key in tuple(self.requests):
                if request_key[:2] == key:
                    del self.requests[request_key]
            for rid, run in tuple(self.runs.items()):
                if (run.workspace_id, run.session_id) == key:
                    del self.runs[rid]
            return {"removed": True}
        except (FileNotFoundError, ValueError):
            raise RequestError(404, "session", "会话不存在。") from None
        except SessionBusy as error:
            raise RequestError(409, "busy", str(error)) from None
        except (OSError, RuntimeError):
            raise RequestError(409, "session_state", "无法删除会话。") from None
        finally:
            if lock is not None:
                lock.close()
            self.deleting.remove(key)

    @staticmethod
    def _unsaved_workspace(
        current: tuple[tuple[str, str], SharedSession] | None,
    ) -> str | None:
        return (
            current[0][0]
            if current and not current[1].runtime.saved and current[1].conversation.messages()
            else None
        )

    @staticmethod
    def _run_activity(run: Run | None) -> dict | None:
        if run is None:
            return None
        return {
            "workspace_id": run.workspace_id,
            "session_id": run.session_id,
            "run_id": run.id,
            **({"main_session_id": run.main_session_id} if run.main_session_id else {}),
            "pending": any(item.decision is None for item in run.approvals.values()),
        }

    def runtime(self) -> dict:
        unsaved_workspace_id = self._unsaved_workspace(self.current)
        side_unsaved_workspace_id = self._unsaved_workspace(self._side_current)
        return {
            "id": self.id,
            "active": self._run_activity(self.active),
            "side_active": self._run_activity(self._side_active),
            "unsaved": unsaved_workspace_id is not None,
            "unsaved_workspace_id": unsaved_workspace_id,
            "side_unsaved": side_unsaved_workspace_id is not None,
            "side_unsaved_workspace_id": side_unsaved_workspace_id,
        }

    def start(self, wid: str, sid: str, request, *, origin: Origin = "user") -> dict:
        key = wid, sid, request.request_id
        parameters = (
            request.text,
            request.model_key or request.model_id,
            request.reasoning_effort,
            request.mode,
            request.subagent_type,
            request.fork_context,
            request.use_original,
            request.discard_unsaved,
            origin,
        )
        if key in self.requests:
            prior, run_id = self.requests[key]
            if parameters != prior:
                raise RequestError(
                    409, "request_conflict", "同一请求编号的内容已变化。"
                )
            return {"run_id": run_id}
        context = self.context(wid, sid)
        workspace = self.workspace(wid)
        options, _ = self.model_options(workspace)
        index = request.model_id
        if request.model_key:
            index = next(
                (
                    index
                    for index, option in enumerate(options)
                    if option.key == request.model_key
                ),
                -1,
            )
        if not 0 <= index < len(options):
            raise RequestError(400, "model", "请先选择可用模型。")
        option = options[index]
        side = self._side_chat(context)
        side_role = None
        if side is not None:
            if self.team_host is not None:
                raise RequestError(409, "side_chat_team", "请先暂停当前团队，再在侧边聊天中发送。")
            if index != self._side_model(side, options):
                raise RequestError(409, "side_chat_model", "侧边聊天绑定的模型已更改或不可用。")
            if request.subagent_type is not None or origin != "user":
                raise RequestError(409, "side_chat_role", "请在主对话中派发子智能体。")
            try:
                selection = None if request.use_original else Selection.load(context)
            except WorktreeError:
                raise RequestError(409, "binding_unavailable", "会话的工作树记录不可用。") from None
            if side.role is not None:
                root = Path(selection.path) if selection else context.work_dir
                side_role = self._side_role(root, options, side.role, side.role_fingerprint)
        if request.reasoning_effort and (
            not option.capability
            or request.reasoning_effort not in option.capability.levels
        ):
            raise RequestError(400, "model_reasoning", "所选模型不支持此推理档位。")
        if self.file_rewind_lock.locked():
            raise RequestError(409, "busy", "正在处理文件回退。")
        active = self._side_active if side is not None else self.active
        current = self._side_current if side is not None else self.current
        if active or self.closing or self.deleting:
            raise RequestError(409, "busy", "已有回合正在运行。")
        if (
            current
            and current[0] != (wid, sid)
            and self._unsaved_workspace(current)
            and not request.discard_unsaved
        ):
            raise RequestError(
                409, "unsaved", "当前会话有未保存内容，切换后只能恢复已保存部分。"
            )

        detail = self.session(wid, sid)
        if detail["archived"]:
            raise RequestError(409, "archived", "请先恢复已归档的会话。")
        command = (
            parse_command(request.text)
            if origin == "user" and request.subagent_type is None
            else None
        )
        manual_compact = command is not None and command.name in {"compact", "c"}
        if manual_compact and command.args:
            raise RequestError(400, "compact_arguments", "用法 /compact（无需参数）。")
        providers = [option.config for option in options]
        if request.reasoning_effort:
            providers[index] = replace(
                option.config, reasoning_effort=request.reasoning_effort
            )
        config = (
            replace(workspace.config, providers=providers)
            if workspace.config
            else Config(providers)
        )
        effective_workspace = replace(workspace, config=config)
        mode, _ = parse_mode(request.mode)
        if side_role is not None:
            mode = effective_mode(mode, side_role)
        disabled_tools = self.tool_settings.disabled()
        mcp = (
            McpConfig()
            if mode is Mode.PLAN
            else self.mcp_settings.enabled_config(workspace.root)
        )
        self.redactions.setdefault(wid, set()).update(
            value for server in mcp.servers.values() for value in server_secrets(server)
        )
        secrets = self.secrets(wid)
        run_id = uuid4().hex
        trace_operation = "chat"
        if manual_compact:
            trace_operation = "compact"
        elif request.subagent_type is not None:
            trace_operation = "subagent"
        run = Run(
            wid,
            sid,
            run_id,
            mask_credentials(request.text, secrets),
            index,
            mode=mode,
            origin=origin,
            operation="compact" if manual_compact else None,
            main_session_id=side.parent_id if side is not None else None,
            trace=RunTrace(
                workspace.root,
                run_id=run_id,
                session_id=sid,
                model=option.config.model,
                operation=trace_operation,
                secrets=secrets,
            ),
        )
        if detail["run"] and current and current[0] == (wid, sid):
            run.history = history_items(current[1].conversation.messages(), secrets)
        elif detail["run"]:
            context = self.context(wid, sid)
            try:
                run.history = history_items(load_session(context).messages, secrets)
            except FileNotFoundError:
                run.history = []
        else:
            run.history = detail["history"]
        run.saved = detail["saved"]
        run.stats = detail["stats"]
        run.model_name = mask_credentials(option.config.name, secrets)
        self.runs[run.id] = run
        if side is None:
            self.active = run
        else:
            self._side_active = run
        self.requests[key] = parameters, run.id
        run.emit("run.started")
        if not manual_compact:
            run.emit("user.message", text=run.question, origin=origin)
        run.task = asyncio.create_task(
            self.drive(
                run,
                effective_workspace,
                request.text,
                request.use_original,
                disabled_tools=disabled_tools,
                mcp=mcp,
                subagent_type=request.subagent_type,
                fork_context=request.fork_context,
                side_role=side_role,
            )
        )
        return {"run_id": run.id}

    async def activate(
        self, run: Run, workspace: Workspace, original: bool
    ) -> SharedSession:
        key = run.workspace_id, run.session_id
        async with self.team_lock:
            if run.main_session_id and self.team_host is not None:
                raise ResumeError("请先暂停当前团队，再在侧边聊天中发送。")
            if not run.main_session_id:
                if self.team_host is not None and self.team_owner != key:
                    await self._release_team()
                if self.team_host is not None:
                    await self.team_host.set_mode(run.mode)
        async with self._session_transition:
            return await self._activate_session(run, workspace, original, key)

    async def _activate_session(
        self, run: Run, workspace: Workspace, original: bool, key: tuple[str, str]
    ) -> SharedSession:
        previous = self._side_current if run.main_session_id else self.current
        if previous and run.mode is Mode.PLAN:
            await previous[1].runtime.hook_state.cancel_tasks(execution=True)
        if previous and previous[0] == key:
            session = previous[1]
            session.mode = run.mode
            return session
        context = self.context(*key)
        if run.main_session_id:
            info = await asyncio.to_thread(session_info, context, SessionPresentation())
            if info is None:
                raise ResumeError("侧边聊天的快照无法读取。")
        else:
            infos = await asyncio.to_thread(list_sessions, workspace.root)
            info = next((item for item in infos if item.session_id == run.session_id), None)
        selected = (
            self.drafts.get(key, (context, workspace))[1] if not info else workspace
        )
        if selected is not workspace:
            selected = Workspace(
                workspace.root,
                selected.path,
                workspace.config,
                workspace.config_error,
                selected.binding,
            )
        manager = self._workspace_manager(run.workspace_id)
        with observe_model_calls(run.observe_model_call):
            session = await open_session(
                selected,
                context,
                info,
                run.model,
                run.cancel,
                mode=run.mode,
                original=original,
                manager=manager,
                secrets=self.secrets(run.workspace_id),
                compact_on_resume=run.operation != "compact",
                use_memory=run.main_session_id is None,
                mutation_lock=self._mutation_locks.setdefault(run.workspace_id, asyncio.Lock()),
            )
        if run.main_session_id:
            self._side_current = key, session
        else:
            self.current = key, session
        if previous:
            old = previous[1]
            keep = old.runtime.has_real_user and old.runtime.saved
            await self._close_session(old, mode=Mode.PLAN if run.mode is Mode.PLAN else None)
            if not keep:
                self.drafts.pop(previous[0], None)
            latest = self.latest(*previous[0])
            if latest and not latest.saved:
                for run_id, past in tuple(self.runs.items()):
                    if (past.workspace_id, past.session_id) == previous[0]:
                        del self.runs[run_id]
        return session

    async def drive(
        self,
        run: Run,
        workspace: Workspace,
        text: str,
        original: bool,
        *,
        disabled_tools: frozenset[str],
        mcp: McpConfig,
        subagent_type: str | None,
        fork_context: bool,
        side_role: Role | None = None,
    ) -> None:
        session = None
        metrics = TurnUsageMetrics(run.id)
        foreground: TaskRun | None = None
        reason = ""
        trace_error = None
        outcome = "error"
        compact = (
            CompactEvent(TriggerKind.MANUAL, 0) if run.operation == "compact" else None
        )
        secrets = self.secrets(run.workspace_id)
        redactor = TextRedactor(secrets)
        reasoning_redactor = TextRedactor(secrets)
        reasoning_remaining = 12_000
        observations: deque[ObservedWrite | None] = deque()
        loop = asyncio.get_running_loop()
        model_calls = ExitStack()

        def publish_reasoning(text: str):
            nonlocal reasoning_remaining
            delta = text[:reasoning_remaining]
            if delta:
                reasoning_remaining -= len(delta)
                run.emit("reasoning.delta", text=delta)

        def enqueue(observation: ObservedWrite | None):
            observations.append(observation)
            loop.call_soon_threadsafe(drain_observations)

        def observe(call_id, checkout, transaction, change, before, after):
            enqueue(
                ObservedWrite.capture(
                    call_id, checkout, transaction, change, before, after, secrets
                )
            )

        def drain_observations():
            while observations:
                observation = observations.popleft()
                run.effects_possible = True
                if observation is None:
                    if run.changes.mark_incomplete():
                        run.emit("file.coverage", incomplete=True)
                elif delta := run.changes.record(observation, secrets):
                    run.emit("file.change", **delta)

        try:
            session = await self.activate(run, workspace, original)
            model_calls.enter_context(
                observe_model_calls(run.observe_model_call, log=session.call_log)
            )
            run.saved = session.runtime.saved
            for notice in session.notices:
                run.emit("notice", message=mask_credentials(notice, secrets))
            session.notices.clear()
            provider = session.provider(workspace.providers[run.model], secrets)
            runtime = session.runtime

            async def record_model_usage(
                usage: Usage | None, call: ModelCallTiming | None, *, required: bool = True
            ) -> None:
                if usage is not None and not usage.input_includes_cache:
                    usage = replace(
                        usage,
                        input_tokens=usage_anchor(usage) - usage.output_tokens,
                        input_includes_cache=True,
                    )
                if usage is not None:
                    archived = await archive_usage(
                        runtime, usage, session.usage_incomplete, required=required
                    )
                    run.emit("usage", usage=asdict(usage))
                    if not archived and not required:
                        return
                if call is not None:
                    metrics.add_call(
                        ModelUsageSnapshot(
                            provider.model,
                            runtime.context_window,
                            call.elapsed_ns,
                            call.first_token_ns,
                            usage.input_tokens if usage is not None else None,
                            usage.output_tokens if usage is not None else None,
                        ),
                        usage.cache_read if usage is not None and usage.cache_read_reported else None,
                    )

            async def record_compact_usage(usage: Usage, call: ModelCallTiming) -> None:
                await record_model_usage(usage, call, required=False)

            compact_provider = CompactUsageProvider(provider, record_compact_usage)
            if compact is not None:
                registry = session.registry.scoped(
                    session.registry.names() - disabled_tools
                )
                skills = await asyncio.to_thread(
                    build_skill_service, runtime.session.operation_root, registry
                )
                if side_role is not None:
                    registry = scoped_registry(
                        registry, session.runtime.session.operation_root, side_role,
                        background=False, readonly=run.mode is Mode.PLAN,
                    )
                agent = session.agent(
                    provider, registry=registry, skills=skills, compact_provider=compact_provider,
                    role=side_role,
                )
                async with aclosing(
                    agent.run_force_compact(session.conversation, run.mode, run.cancel)
                ) as updates:
                    async for event in updates:
                        if event.after_tokens is not None:
                            compact, outcome = event, "success"
                        elif run.cancel.is_set():
                            outcome = "cancelled"
                        elif event.error:
                            compact, reason = event, event.error
                            trace_error = "上下文压缩失败。"
                        else:
                            compact = event
                            run.emit("compact", detail=compact_detail(compact, secrets))
                if outcome != "success" and run.cancel.is_set():
                    outcome, reason = "cancelled", ""
                return
            if run.origin == "team":
                reason, notes = "", ()
            else:
                reason, notes = await check_submission(
                    session.hooks, session.runtime, run.mode, text, run.cancel
                )
            if run.cancel.is_set():
                outcome = "cancelled"
            elif reason:
                outcome = "blocked"
                trace_error = "提交钩子阻止了本轮。"
            else:
                team = (
                    self.team_host
                    if run.main_session_id is None
                    and self.team_owner == (run.workspace_id, run.session_id)
                    else None
                )
                operation_root = session.runtime.session.operation_root
                can_create_team = (
                    run.origin == "user"
                    and run.main_session_id is None
                    and run.mode is not Mode.PLAN
                    and any((path / ".git").exists() for path in (operation_root, *operation_root.parents))
                )

                async def create_team(name: str) -> TeamHost:
                    return await self.create_team_for_turn(run, workspace, session, name)

                events = run_with_connectors(
                    session,
                    workspace.providers,
                    run,
                    provider,
                    text,
                    notes,
                    disabled_tools=disabled_tools,
                    mcp=mcp,
                    compact_provider=compact_provider,
                    subagent_type=subagent_type,
                    fork_context=fork_context,
                    side_role=side_role,
                    workspace=workspace,
                    team=team,
                    create_team=create_team if can_create_team and team is None else None,
                    acquire_worktrees=lambda: self._open_worktrees(run, session, workspace),
                    observe_write=observe,
                    note_untracked=lambda: enqueue(None),
                )
                async with aclosing(events):
                    async for event in events:
                        drain_observations()
                        if event.foreground_task is not None:
                            foreground = event.foreground_task
                        if foreground is not None:
                            self.publish_subagent(run, foreground, secrets)
                        if event.public_reasoning and reasoning_remaining:
                            if delta := redactor.flush():
                                run.emit("assistant.delta", text=delta)
                            publish_reasoning(
                                reasoning_redactor.push(event.public_reasoning)
                            )
                        if (
                            event.text
                            or event.tool
                            or event.approval
                            or event.compact
                            or event.notice
                            or event.done
                            or event.err
                        ):
                            publish_reasoning(reasoning_redactor.flush())
                        if event.text and (delta := redactor.push(event.text)):
                            run.emit("assistant.delta", text=delta)
                        if (
                            event.tool
                            and event.tool.phase is Phase.START
                            and (delta := redactor.flush())
                        ):
                            run.emit("assistant.delta", text=delta)
                        if event.tool:
                            self.tool_event(run, event.tool, secrets)
                            if event.tool.execution_ns is not None:
                                metrics.add_tool(event.tool.execution_ns)
                        if event.approval:
                            self.publish_approval(run, event.approval, secrets)
                        if event.usage is not None or event.model_call is not None:
                            await record_model_usage(event.usage, event.model_call)
                        if event.compact:
                            run.emit(
                                "compact", detail=compact_detail(event.compact, secrets)
                            )
                        if event.notice:
                            run.emit(
                                "notice",
                                message=mask_credentials(event.notice, secrets),
                            )
                            reason = event.notice
                        if event.err:
                            reason = (
                                str(event.err)
                                if isinstance(event.err, ProviderError)
                                else "模型请求失败。"
                            )
                            trace_error = (
                                str(ProviderError(event.err.kind))
                                if isinstance(event.err, ProviderError)
                                else "模型请求失败。"
                            )
                        if event.outcome:
                            outcome = event.outcome
        except asyncio.CancelledError:
            outcome = "cancelled"
        except BindingUnavailable as exc:
            reason, outcome = str(exc), "binding_unavailable"
            trace_error = "会话绑定的工作树不可用。"
        except (ResumeError, WorktreeError) as exc:
            reason = str(exc)
            trace_error = "无法打开会话或工作树。"
        except Exception:  # noqa: BLE001 — renderer receives data-safe errors only.
            reason = "本轮无法完成，请检查工作区或模型配置。"
            trace_error = reason
        finally:
            model_calls.close()
            drain_observations()
            if foreground is not None:
                self.publish_subagent(run, foreground, secrets)
            publish_reasoning(reasoning_redactor.flush())
            if delta := redactor.flush():
                run.emit("assistant.delta", text=delta)
            if session is not None:
                if metrics.model_ns is not None or metrics.tool_ns is not None:
                    await session.runtime.archive(
                        Record("usage_metrics", usage_metrics=metrics), required=False
                    )
                try:
                    loaded = await asyncio.to_thread(load_session, session.runtime.session)
                except OSError:
                    pass
                else:
                    run.stats = public(conversation_stats(loaded), secrets)
                run.saved = session.runtime.saved
                if compact is not None and session.runtime.archive_notice:
                    run.emit(
                        "notice",
                        message=mask_credentials(
                            session.runtime.archive_notice, secrets
                        ),
                    )
                    session.runtime.archive_notice = ""
            self.invalidate_approvals(run)
            run.status = "finished"
            run.outcome = outcome
            run.message = mask_credentials(reason or "", secrets)
            if compact is not None:
                run.emit(
                    "compact",
                    detail={
                        **compact_detail(compact, secrets),
                        "outcome": outcome,
                        "error": run.message,
                    },
                )
            if self._side_active is run:
                self._side_active = None
            elif self.active is run:
                self.active = None
            run.emit(
                "run.finished",
                trace_error=(trace_error or "本轮处理失败。")
                if outcome in {"error", "blocked", "binding_unavailable"}
                else None,
                outcome=outcome,
                message=run.message,
                saved=run.saved,
                effects_possible=run.effects_possible,
                stats=run.stats,
            )
            while len(self.runs) > 12:
                old = next(item for item in self.runs.values() if item.status == "finished")
                del self.runs[old.id]

    def tool_event(self, run: Run, tool, secrets: tuple[str, ...]) -> None:
        run.trace_tool(tool)
        result = tool.result
        if (
            tool.name in {"edit_file", "write_file", "bash"}
            and result
            and not result.is_error
        ):
            run.effects_possible = True
        run.emit(
            "tool." + tool.phase.value,
            **public(
                {
                    "call_id": tool.call_id,
                    "name": tool.name,
                    "args": tool.args_preview,
                    "file_path": tool.file_path,
                    "result": {
                        "text": result.content,
                        "is_error": result.is_error,
                        "status": tool.status
                        or ("failed" if result.is_error else "succeeded"),
                        "exit_code": result.exit_code,
                    }
                    if result
                    else None,
                },
                secrets,
            ),
        )

    @staticmethod
    def publish_subagent(run: Run, task: TaskRun, secrets: tuple[str, ...]) -> None:
        role = task.worker.role.name if isinstance(task.worker, ChildRunner) else ""
        detail = public(
            {
                "name": task.name or role,
                "description": task.label,
                "result": task.result,
                "error": task.error,
                "last_activity": task.last_activity,
            },
            secrets,
        )
        detail.update(id=task.id, status=task.status, tool_count=task.tool_count)
        if run.subagent != detail:
            run.emit("subagent.state", task=detail)

    def publish_approval(self, run: Run, request, secrets: tuple[str, ...]) -> None:
        approval_id = uuid4().hex
        try:
            arguments = json.loads(request.details or "{}")
        except ValueError:
            arguments = None
        display = public(
            {
                "id": approval_id,
                "call_id": request.call_id,
                "name": request.name,
                "args": arguments if isinstance(arguments, dict) else {},
                "disclosure": "" if isinstance(arguments, dict) else request.details,
                "reason": request.reason,
                "allow_rule": request.allow_rule if request.allow_forever else "",
                "operation_dir": request.operation_dir,
            },
            secrets,
        )
        if request.task_id:
            display["task_id"] = request.task_id
        run.approvals[approval_id] = Approval(request, display)
        run.trace_approval(approval_id, request)
        run.emit("approval.requested", approval=display)

    def run(self, wid: str, sid: str, rid: str) -> Run:
        self.workspace(wid)
        run = self.runs.get(rid)
        if run and (run.workspace_id, run.session_id) == (wid, sid):
            return run
        if any(
            key[:2] == (wid, sid) and value[1] == rid
            for key, value in self.requests.items()
        ):
            raise RequestError(410, "expired", "运行快照已释放，请读取会话存档。")
        raise RequestError(404, "run", "该运行不属于此会话。")

    def decide(self, run: Run, approval_id: str, decision: str) -> dict:
        approval = run.approvals.get(approval_id)
        if approval is None:
            raise RequestError(404, "approval", "审批请求不存在。")
        if approval.decision != decision:
            if (
                approval.decision
                or run.cancel.is_set()
                or run.status != "running"
                or approval.request.respond.done()
            ):
                raise RequestError(409, "approval_closed", "这次请求已结算或已停止。")
            choices = {"allow": Outcome.ALLOW_ONCE, "deny": Outcome.DENY_ONCE}
            if approval.display["allow_rule"]:
                choices["always"] = Outcome.ALLOW_FOREVER
            if decision not in choices:
                raise RequestError(400, "decision", "此请求不支持该决定。")
            approval.decision = decision
            if decision != "deny" and approval.request.name in {
                "edit_file",
                "write_file",
                "bash",
            }:
                run.effects_possible = True
            approval.request.respond.set_result(choices[decision])
            run.settle_approval(approval_id, decision)
        return {"id": approval_id, "decision": decision}

    def invalidate_approvals(self, run: Run) -> None:
        for approval_id, approval in run.approvals.items():
            if approval.decision is None:
                approval.decision = "cancelled"
                run.settle_approval(approval_id, "cancelled")

    def stop(self, run: Run) -> dict:
        if run.status == "running":
            run.status = "stopping"
            run.cancel.set()
            self.invalidate_approvals(run)
            run.emit("run.stopping")
        return run.snapshot()

    async def shutdown(self) -> None:
        self.closing = True
        tasks = []
        for run in (self.active, self._side_active):
            if run is None:
                continue
            self.stop(run)
            if run.task is not None:
                tasks.append(run.task)
        await asyncio.gather(*tasks, return_exceptions=True)
        async with self.team_lock:
            await self._release_team()
        async with self.file_rewind_lock, self._session_transition:
            try:
                if self.current:
                    _, session = self.current
                    self.current = None
                    await self._close_session(session)
            finally:
                if self._side_current:
                    _, session = self._side_current
                    self._side_current = None
                    await self._close_session(session)
