import asyncio
import json
from collections import Counter, deque
from contextlib import aclosing, asynccontextmanager
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path
from time import monotonic
from uuid import uuid4

from ..agent.event import Phase
from ..application.hooks import check_submission
from ..application.resume import ResumeError
from ..application.session import (
    BindingUnavailable,
    SharedSession,
    archive_usage,
    open_session,
)
from ..application.workspace import Workspace
from ..compact.state import SessionContext
from ..config import Config, ProviderConfig
from ..llm import Message, ProviderError, mask_credentials
from ..permission import Mode, Outcome, parse_mode
from ..session import list_sessions, load_session
from ..session.list import session_info
from ..session.manage import SessionBusy, cleanup_deleted, remove_session
from ..session.presentation import SessionPresentation, presentation_lock
from ..tool.file_history import HistoryError
from ..worktree.models import WorktreeError
from ..worktree.session import Selection
from .file_rewind import (
    FileRewindError,
    FileRewindPreview,
    file_rewind_scope,
    history_error,
    saved_checkpoints,
)
from .model_providers import ModelProviders
from .run_changes import ObservedWrite, RunChanges
from .runs import Approval, Run, TextRedactor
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
    reasoning: bool = False


def public(value, secrets: tuple[str, ...]):
    if isinstance(value, str):
        return mask_credentials(value, secrets)
    if isinstance(value, dict):
        return {key: public(item, secrets) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [public(item, secrets) for item in value]
    return value


def history_items(messages: list[Message], secrets: tuple[str, ...]) -> list[dict]:
    return [public(asdict(message), secrets) for message in messages]


class DesktopService:
    def __init__(self, *, catalog: ModelProviders | None = None) -> None:
        self.id = uuid4().hex
        self.catalog = catalog if catalog is not None else ModelProviders()
        self.workspaces: dict[str, Workspace] = {}
        self.paths: dict[Path, str] = {}
        self.drafts: dict[tuple[str, str], tuple[SessionContext, Workspace]] = {}
        self.creates: dict[tuple[str, str], str] = {}
        self.requests: dict[tuple[str, str, str], tuple[tuple, str]] = {}
        self.runs: dict[str, Run] = {}
        self.current: tuple[tuple[str, str], SharedSession] | None = None
        self.active: Run | None = None
        self.deleting: set[tuple[str, str]] = set()
        self.closing = False
        self.file_rewind_lock = asyncio.Lock()
        self.file_rewind_previews: dict[str, FileRewindPreview] = {}
        self.redactions: dict[str, set[str]] = {}

    def secrets(self, workspace_id: str) -> tuple[str, ...]:
        return tuple(self.catalog.secrets.union(self.redactions.get(workspace_id, ())))

    def workspace(self, workspace_id: str) -> Workspace:
        try:
            return self.workspaces[workspace_id]
        except KeyError:
            raise RequestError(404, "workspace", "工作区不存在。") from None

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
            options.append(
                ModelOption(
                    f"workspace:{identity}:{counts[identity]}", provider.name, provider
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
                        model.reasoning,
                    )
                )
        return options, default_index

    def workspace_info(self, workspace_id: str) -> dict:
        workspace = self.workspace(workspace_id)
        options, default_index = self.model_options(workspace)
        config_error = workspace.config_error
        if options and config_error.startswith("配置文件不存在 "):
            config_error = ""
        secrets = self.secrets(workspace_id)
        info = public(
            {
                "path": str(workspace.root),
                "name": workspace.root.name or str(workspace.root),
                "selected_path": str(workspace.path),
                "operation_path": workspace.binding or str(workspace.root),
                "config_error": config_error,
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
                "reasoning": option.reasoning,
            }
            for index, option in enumerate(options)
        ]
        info["default_model_id"] = default_index
        return info

    async def _resolve_workspace(self, path: str) -> Workspace:
        try:
            workspace = Workspace.open(Path(path))
            workspace_id = self.paths.get(workspace.root)
            current = (
                self.current[1]
                if self.current and self.current[0][0] == workspace_id
                else None
            )
            if workspace.binding and current and current.manager:
                tree = workspace.selected_tree(current.manager)
                await current.manager.validate(tree)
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
        same_session = self.current is not None and self.current[0] == (wid, sid)
        current = self.current[1] if same_session and self.current is not None else None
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
        run = self.active
        if run and (run.workspace_id, run.session_id) == (wid, sid):
            raise RequestError(409, "busy", "请等待该会话的回合结束。")
        if self.current and self.current[0] == (wid, sid) and self.runtime()["unsaved"]:
            raise RequestError(409, "unsaved", "该会话有未保存内容。")

    @asynccontextmanager
    async def file_rewind_operation(self, wid: str, sid: str):
        context = self.context(wid, sid)
        if (
            self.active
            or self.closing
            or self.deleting
            or self.file_rewind_lock.locked()
        ):
            raise RequestError(409, "busy", "请等待当前操作结束后再回退文件。")
        current = (
            self.current[1] if self.current and self.current[0] == (wid, sid) else None
        )
        peer = self.current[1] if self.current and self.current[0][0] == wid else None
        if current and not current.runtime.saved:
            raise RequestError(409, "unsaved", "该会话有未保存内容。")
        if peer and any(
            not task.readonly and (task.status == "running" or task.settling)
            for task in peer.runtime.tasks.list()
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
                    if (
                        peer
                        and peer is not current
                        and peer.runtime.session.operation_root == scope.history.root
                    ):
                        peer.registry.invalidate_file_reads()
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
        self.check_session_idle(wid, sid)
        key = wid, sid
        is_current = self.current is not None and self.current[0] == key
        # Activation may still be releasing the previous current session.
        if is_current and self.active is not None:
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
            if is_current and self.current is not None:
                _, current = self.current
                self.current = None
                await current.close()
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

    def runtime(self) -> dict:
        run = self.active
        current = self.current
        unsaved_workspace_id = (
            current[0][0]
            if current and not current[1].runtime.saved and current[1].conversation.messages()
            else None
        )
        return {
            "id": self.id,
            "active": {
                "workspace_id": run.workspace_id,
                "session_id": run.session_id,
                "run_id": run.id,
                "pending": any(
                    item.decision is None for item in run.approvals.values()
                ),
            }
            if run
            else None,
            "unsaved": unsaved_workspace_id is not None,
            "unsaved_workspace_id": unsaved_workspace_id,
        }

    def start(self, wid: str, sid: str, request) -> dict:
        key = wid, sid, request.request_id
        parameters = (
            request.text,
            request.model_key or request.model_id,
            request.reasoning_effort,
            request.mode,
            request.use_original,
            request.discard_unsaved,
        )
        if key in self.requests:
            prior, run_id = self.requests[key]
            if parameters != prior:
                raise RequestError(
                    409, "request_conflict", "同一请求编号的内容已变化。"
                )
            return {"run_id": run_id}
        self.context(wid, sid)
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
        if request.reasoning_effort and not option.reasoning:
            raise RequestError(400, "model_reasoning", "所选模型未启用推理等级。")
        if self.file_rewind_lock.locked():
            raise RequestError(409, "busy", "正在处理文件回退。")
        if self.active or self.closing or self.deleting:
            raise RequestError(409, "busy", "已有回合正在运行。")
        if (
            self.current
            and self.current[0] != (wid, sid)
            and self.runtime()["unsaved"]
            and not request.discard_unsaved
        ):
            raise RequestError(
                409, "unsaved", "当前会话有未保存内容，切换后只能恢复已保存部分。"
            )

        detail = self.session(wid, sid)
        if detail["archived"]:
            raise RequestError(409, "archived", "请先恢复已归档的会话。")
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
        secrets = self.secrets(wid)
        mode, _ = parse_mode(request.mode)
        run = Run(
            wid,
            sid,
            uuid4().hex,
            mask_credentials(request.text, secrets),
            index,
            mode=mode,
        )
        if detail["run"] and self.current and self.current[0] == (wid, sid):
            run.history = history_items(
                self.current[1].conversation.messages(), secrets
            )
        elif detail["run"]:
            context = self.context(wid, sid)
            try:
                run.history = history_items(load_session(context).messages, secrets)
            except FileNotFoundError:
                run.history = []
        else:
            run.history = detail["history"]
        run.saved = detail["saved"]
        run.model_name = mask_credentials(option.config.name, secrets)
        self.runs[run.id] = self.active = run
        self.requests[key] = parameters, run.id
        run.emit("run.started")
        run.emit("user.message", text=run.question)
        run.task = asyncio.create_task(
            self.drive(run, effective_workspace, request.text, request.use_original)
        )
        return {"run_id": run.id}

    async def activate(
        self, run: Run, workspace: Workspace, original: bool
    ) -> SharedSession:
        key = run.workspace_id, run.session_id
        previous = self.current
        if previous and run.mode is Mode.PLAN:
            await previous[1].runtime.hook_state.cancel_tasks(execution=True)
        if previous and previous[0] == key:
            session = previous[1]
            session.mode = run.mode
            return session
        context = self.context(*key)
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
        manager = previous[1].manager if previous and previous[0][0] == key[0] else None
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
        )
        if previous:
            old = previous[1]
            if session.manager is not None and session.manager is old.manager:
                if old.tree is not None:
                    await old.manager.release(old.tree.name)
                old.manager = old.tree = None
            keep = old.runtime.has_real_user and old.runtime.saved
            await old.close(mode=Mode.PLAN if run.mode is Mode.PLAN else None)
            if not keep:
                self.drafts.pop(previous[0], None)
            latest = self.latest(*previous[0])
            if latest and not latest.saved:
                for run_id, past in tuple(self.runs.items()):
                    if (past.workspace_id, past.session_id) == previous[0]:
                        del self.runs[run_id]
        self.current = key, session
        return session

    async def drive(
        self, run: Run, workspace: Workspace, text: str, original: bool
    ) -> None:
        session = None
        reason = ""
        outcome = "error"
        secrets = self.secrets(run.workspace_id)
        redactor = TextRedactor(secrets)
        reasoning_redactor = TextRedactor(secrets)
        reasoning_remaining = 12_000
        observations: deque[ObservedWrite | None] = deque()
        loop = asyncio.get_running_loop()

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
            run.saved = session.runtime.saved
            for notice in session.notices:
                run.emit("notice", message=mask_credentials(notice, secrets))
            session.notices.clear()
            provider = session.provider(workspace.providers[run.model], secrets)
            reason, notes = await check_submission(
                session.hooks, session.runtime, run.mode, text, run.cancel
            )
            if run.cancel.is_set():
                outcome = "cancelled"
            elif reason:
                outcome = "blocked"
            else:
                events = session.agent(
                    provider,
                    observe_write=observe,
                    note_untracked=lambda: enqueue(None),
                ).run(
                    session.conversation,
                    text,
                    run.mode,
                    run.cancel,
                    submission_notes=notes,
                    turn_id=run.id,
                    include_public_reasoning=True,
                )
                async with aclosing(events):
                    async for event in events:
                        drain_observations()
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
                        if event.approval:
                            self.publish_approval(run, event.approval, secrets)
                        if event.usage:
                            await archive_usage(
                                session.runtime, event.usage, session.usage_incomplete
                            )
                            run.emit("usage", usage=asdict(event.usage))
                        if event.compact:
                            run.emit(
                                "compact",
                                detail=public(
                                    {
                                        **asdict(event.compact),
                                        "trigger": event.compact.trigger.value,
                                    },
                                    secrets,
                                ),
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
                        if event.outcome:
                            outcome = event.outcome
        except asyncio.CancelledError:
            outcome = "cancelled"
        except BindingUnavailable as exc:
            reason, outcome = str(exc), "binding_unavailable"
        except (ResumeError, WorktreeError) as exc:
            reason = str(exc)
        except Exception:  # noqa: BLE001 — renderer receives data-safe errors only.
            reason = "本轮无法完成，请检查工作区或模型配置。"
        finally:
            drain_observations()
            publish_reasoning(reasoning_redactor.flush())
            if delta := redactor.flush():
                run.emit("assistant.delta", text=delta)
            if session is not None:
                run.saved = session.runtime.saved
            self.invalidate_approvals(run)
            run.status = "finished"
            run.outcome = outcome
            run.message = mask_credentials(reason or "", secrets)
            self.active = None
            run.emit(
                "run.finished",
                outcome=outcome,
                message=run.message,
                saved=run.saved,
                effects_possible=run.effects_possible,
            )
            while len(self.runs) > 12:
                del self.runs[next(iter(self.runs))]

    def tool_event(self, run: Run, tool, secrets: tuple[str, ...]) -> None:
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

    def publish_approval(self, run: Run, request, secrets: tuple[str, ...]) -> None:
        approval_id = uuid4().hex
        display = public(
            {
                "id": approval_id,
                "call_id": request.call_id,
                "name": request.name,
                "args": json.loads(request.details or "{}"),
                "reason": request.reason,
                "allow_rule": request.allow_rule if request.allow_forever else "",
                "operation_dir": request.operation_dir,
            },
            secrets,
        )
        run.approvals[approval_id] = Approval(request, display)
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
            run.emit("approval.settled", approval_id=approval_id, decision=decision)
        return {"id": approval_id, "decision": decision}

    def invalidate_approvals(self, run: Run) -> None:
        for approval_id, approval in run.approvals.items():
            if approval.decision is None:
                approval.decision = "cancelled"
                run.emit(
                    "approval.settled", approval_id=approval_id, decision="cancelled"
                )

    def stop(self, run: Run) -> dict:
        if run.status == "running":
            run.status = "stopping"
            run.cancel.set()
            self.invalidate_approvals(run)
            run.emit("run.stopping")
        return run.snapshot()

    async def shutdown(self) -> None:
        self.closing = True
        if self.active is not None:
            run = self.active
            self.stop(run)
            if run.task is not None:
                await run.task
        async with self.file_rewind_lock:
            if self.current:
                _, session = self.current
                self.current = None
                await session.close()
