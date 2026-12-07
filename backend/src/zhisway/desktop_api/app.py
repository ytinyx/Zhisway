import asyncio
import json
import secrets
import sqlite3
from base64 import b64decode
from binascii import Error as DecodeError
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.params import Path as PathParameter
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    ValidationInfo,
    field_validator,
)

from ..compact.state import SESSION_ID
from ..config import ReasoningEffort
from ..permission import parse_mode
from ..session.presentation import validate_title
from ..skills.install import MAX_DOWNLOAD
from .mcp_settings import McpServerInput, McpSettingsError
from .model_providers import (
    CatalogError,
    DefaultModel,
    DiscoverModelsInput,
    ModelProviders,
    ProviderInput,
)
from .run_trace import read_run_trace, read_run_traces
from .runtime_logs import RuntimeLogs, read_runtime_logs
from .service import DesktopService, RequestError
from .skill_settings import SkillSettingsError
from .team_requests import DesktopTeamRequest
from .tool_settings import ToolSettingsError


class WorkspaceRequest(BaseModel):
    path: str = Field(min_length=1, max_length=32767)


class RegisterWorkspaceRequest(WorkspaceRequest):
    expected_root: str | None = Field(default=None, min_length=1, max_length=32767)


class KeyedRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)


class FileRewindRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["default", "acceptEdits", "plan", "bypassPermissions"] = "default"


class PreviewFileRewindRequest(FileRewindRequest):
    checkpoint_id: str = Field(pattern=r"^[0-9a-f]{12}$")


class ConfirmFileRewindRequest(FileRewindRequest):
    preview_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class StartRequest(KeyedRequest):
    text: str = Field(min_length=1, max_length=500_000)
    model_id: int = Field(ge=0)
    model_key: str | None = Field(default=None, min_length=1, max_length=768)
    reasoning_effort: ReasoningEffort | None = None
    mode: Literal["default", "acceptEdits", "plan", "bypassPermissions"] = "default"
    subagent_type: StrictStr | None = Field(default=None, pattern=r"^[a-z0-9-]{1,32}$")
    fork_context: StrictBool = False
    use_original: bool = False
    discard_unsaved: bool = False

    @field_validator("text")
    @classmethod
    def nonblank(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("消息不能为空")
        return text

    @field_validator("fork_context")
    @classmethod
    def fork_requires_role(cls, fork_context: bool, info: ValidationInfo) -> bool:
        if fork_context and info.data.get("subagent_type") is None:
            raise ValueError("Fork 当前对话需要指定子智能体角色")
        return fork_context


class CreateSideChatRequest(KeyedRequest):
    role: StrictStr | None = Field(default=None, pattern=r"^[a-z0-9-]{1,32}$")
    model_id: int = Field(ge=0)
    model_key: str | None = Field(default=None, min_length=1, max_length=768)
    title: str = Field(default="", max_length=120)


class WakeTeamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: int = Field(ge=0)
    model_key: str | None = Field(default=None, min_length=1, max_length=768)
    reasoning_effort: ReasoningEffort | None = None
    mode: Literal["default", "acceptEdits", "plan", "bypassPermissions"] = "default"
    allow_start: StrictBool = True


class DecideRequest(BaseModel):
    decision: Literal["allow", "deny", "always"]


class RenameSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: StrictStr

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str) -> str:
        return validate_title(value)


class ArchiveSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    archived: StrictBool


class EnableConnector(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class EnableMcp(EnableConnector):
    revision: StrictStr | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class PreviewSkill(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: StrictStr = Field(min_length=1, max_length=255)
    data: StrictStr = Field(min_length=1, max_length=((MAX_DOWNLOAD + 2) // 3) * 4)


def create_app(token: str, *, profile_dir: Path | None = None) -> FastAPI:
    if not token:
        raise ValueError("需要本机服务凭据")
    catalog = ModelProviders(profile_dir)
    service = DesktopService(catalog=catalog, profile_dir=profile_dir)

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            await service.shutdown()

    async def authenticate(authorization: Annotated[str, Header()] = "") -> None:
        value = authorization.encode("utf-8")
        if not secrets.compare_digest(value, f"Bearer {token}".encode()):
            raise HTTPException(401, "本机服务认证失败。")

    app = FastAPI(
        lifespan=lifespan,
        dependencies=[Depends(authenticate)],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.exception_handler(RequestError)
    @app.exception_handler(CatalogError)
    @app.exception_handler(ToolSettingsError)
    @app.exception_handler(McpSettingsError)
    @app.exception_handler(SkillSettingsError)
    async def request_error(_request, error):
        return JSONResponse(
            {"code": error.code, "message": error.message}, error.status
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, _error):
        return JSONResponse({"code": "invalid_input", "message": "请求参数无效。"}, 422)

    workspace = "/v1/workspaces/{wid}"
    session = workspace + "/sessions/{sid}"
    run = session + "/runs/{rid}"
    traces = workspace + "/run-traces"
    providers = "/v1/model-providers"
    tools = "/v1/tool-settings"
    mcp = workspace + "/mcp-settings"
    skills = workspace + "/skill-settings"

    @app.get("/v1/health")
    async def health():
        return {"ready": True, "instance_id": service.id}

    @app.get("/v1/runtime")
    async def runtime():
        return service.runtime()

    @app.get(providers)
    async def model_providers():
        return catalog.info()

    @app.post(providers)
    async def add_provider(body: ProviderInput):
        return await catalog.put(body)

    @app.post(providers + "/discover")
    async def discover_models(body: DiscoverModelsInput):
        return await catalog.discover(body)

    @app.put(providers + "/default")
    async def default_model(body: DefaultModel):
        return catalog.set_default(body)

    @app.patch(providers + "/{provider_id}")
    async def update_provider(provider_id: str, body: ProviderInput):
        return await catalog.put(body, provider_id)

    @app.delete(providers + "/{provider_id}")
    async def remove_provider(provider_id: str):
        return catalog.delete(provider_id)

    @app.get(tools)
    async def list_tools():
        return service.tool_settings.list()

    @app.put(tools + "/{name}")
    async def enable_tool(name: str, body: EnableConnector):
        return service.tool_settings.set_enabled(name, body.enabled)

    @app.get(mcp)
    async def list_mcp(wid: str):
        return service.mcp_settings.list(service.workspace(wid).root)

    @app.post(mcp)
    async def add_mcp(wid: str, body: McpServerInput):
        return service.mcp_settings.add(service.workspace(wid).root, body)

    @app.put(mcp + "/{name}")
    async def enable_mcp(wid: str, name: str, body: EnableMcp):
        if body.enabled and body.revision is None:
            raise RequestError(
                409, "mcp_settings_changed", "请刷新列表后确认启用 MCP 服务。"
            )
        return service.mcp_settings.set_enabled(
            service.workspace(wid).root, name, body.enabled, revision=body.revision
        )

    @app.get(skills)
    async def list_skills(wid: str):
        return await asyncio.to_thread(service.list_skills, wid)

    @app.get(workspace + "/subagents")
    async def subagents(wid: str):
        return await asyncio.to_thread(service.list_subagents, wid)

    @app.post(skills + "/preview")
    async def preview_skill(wid: str, body: PreviewSkill):
        try:
            data = b64decode(body.data, validate=True)
        except (ValueError, DecodeError):
            raise RequestError(422, "invalid_skill", "无法读取技能文件。") from None
        return await asyncio.to_thread(service.preview_skill, wid, body.filename, data)

    @app.post(skills + "/preview/{preview_id}")
    async def install_skill(wid: str, preview_id: str):
        return await asyncio.to_thread(service.install_skill, wid, preview_id)

    @app.delete(skills + "/preview/{preview_id}")
    async def discard_skill(wid: str, preview_id: str):
        service.skill_settings.discard(service.workspace(wid).root, preview_id)

    @app.post("/v1/workspaces")
    async def register(body: RegisterWorkspaceRequest):
        return await service.register(body.path, expected_root=body.expected_root)

    @app.post("/v1/workspaces/preview")
    async def preview_workspace(body: WorkspaceRequest):
        return await service.preview_workspace(body.path)

    @app.get(workspace)
    async def read_workspace(wid: str):
        return service.workspace_info(wid)

    @app.get(workspace + "/files")
    async def files(wid: str, directory: Annotated[str, Query(max_length=4096)] = ""):
        return await service.workspace_files(wid, directory)

    @app.get(workspace + "/runtime-logs")
    async def runtime_logs(wid: str) -> RuntimeLogs:
        root = service.workspace(wid).root
        try:
            return await asyncio.to_thread(read_runtime_logs, root, service.secrets(wid))
        except OSError:
            raise RequestError(
                403, "runtime_logs_unavailable", "无法读取运行日志。"
            ) from None

    async def trace_query(wid: str, read, *args, **kwargs):
        root = service.workspace(wid).root
        active_runs = frozenset(
            run.id
            for run in service.runs.values()
            if run.workspace_id == wid and run.status != "finished"
        )
        try:
            return await asyncio.to_thread(
                read, root, *args, active_runs=active_runs, secrets=service.secrets(wid), **kwargs
            )
        except (OSError, RuntimeError, sqlite3.Error) as error:
            status = 403 if isinstance(error, PermissionError) else 503
            raise RequestError(status, "run_traces_unavailable", "无法读取运行追踪。") from None

    @app.get(traces)
    async def run_traces(
        wid: str,
        session_id: Annotated[str | None, Query(pattern=rf"^{SESSION_ID.pattern}$")] = None,
        offset: Annotated[int, Query(ge=0, le=2**53 - 1)] = 0,
    ):
        return await trace_query(wid, read_run_traces, session_id=session_id, offset=offset)

    @app.get(traces + "/{rid}")
    async def run_trace(wid: str, rid: Annotated[str, PathParameter(pattern=r"^[0-9a-f]{32}$")]):
        result = await trace_query(wid, read_run_trace, rid)
        if result is None:
            raise RequestError(404, "run_trace", "运行追踪不存在。")
        return result

    @app.get(workspace + "/sessions")
    async def sessions(wid: str, archived: bool = False):
        return await service.sessions(wid, archived=archived)

    @app.post(workspace + "/sessions")
    async def create(wid: str, body: KeyedRequest):
        return service.create(wid, body.request_id)

    @app.get(session)
    async def read(wid: str, sid: str):
        return service.session(wid, sid)

    @app.get(session + "/side-chats")
    async def side_chats(wid: str, sid: str):
        return await asyncio.to_thread(service.side_chats, wid, sid)

    @app.post(session + "/side-chats")
    async def create_side_chat(wid: str, sid: str, body: CreateSideChatRequest):
        return await service.create_side_chat(wid, sid, body)

    @app.get(session + "/team")
    async def team_view(wid: str, sid: str):
        return await service.team_view(wid, sid)

    @app.post(session + "/team")
    async def team_action(wid: str, sid: str, body: DesktopTeamRequest):
        return await service.team_action(wid, sid, body)

    @app.post(session + "/team/wake")
    async def wake_team(wid: str, sid: str, body: WakeTeamRequest):
        return await service.wake_team(
            wid,
            sid,
            lambda text: StartRequest(
                request_id=uuid4().hex,
                text=text,
                **body.model_dump(exclude={"allow_start"}),
            ),
            allow_start=body.allow_start,
        )

    @app.patch(session)
    async def patch(
        wid: str, sid: str, body: RenameSessionRequest | ArchiveSessionRequest
    ):
        return service.update_session(wid, sid, **body.model_dump())

    @app.delete(session)
    async def delete(wid: str, sid: str):
        return await service.delete_session(wid, sid)

    @app.get(session + "/checkpoints")
    async def file_checkpoints(wid: str, sid: str):
        return await service.file_checkpoints(wid, sid)

    @app.post(session + "/file-rewind/preview")
    async def preview_file_rewind(wid: str, sid: str, body: PreviewFileRewindRequest):
        return await service.preview_file_rewind(
            wid, sid, body.checkpoint_id, parse_mode(body.mode)[0]
        )

    @app.post(session + "/file-rewind")
    async def confirm_file_rewind(wid: str, sid: str, body: ConfirmFileRewindRequest):
        return await service.confirm_file_rewind(
            wid, sid, body.preview_id, parse_mode(body.mode)[0]
        )

    @app.post(session + "/runs")
    async def start(wid: str, sid: str, body: StartRequest):
        return service.start(wid, sid, body)

    @app.get(run)
    async def snapshot(wid: str, sid: str, rid: str):
        return service.run(wid, sid, rid).snapshot()

    @app.get(run + "/events")
    async def events(
        request: Request,
        wid: str,
        sid: str,
        rid: str,
        last_event_id: Annotated[int | None, Header(ge=0)] = None,
        after: Annotated[int, Query(ge=0)] = 0,
    ):
        state = service.run(wid, sid, rid)
        cursor = last_event_id if last_event_id is not None else after
        if state.expired(cursor) or cursor > state.sequence:
            raise RequestError(409, "cursor", "事件游标已失效，请重新读取快照。")

        async def replay():
            nonlocal cursor
            while not await request.is_disconnected():
                if state.expired(cursor):
                    yield "event: reset\ndata: {}\n\n"
                    return
                changed = state.changed
                for event in tuple(state.events):
                    if event["seq"] > cursor:
                        cursor = event["seq"]
                        # A JSON string stays on one SSE line even with multiline source.
                        yield f"id: {cursor}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                if state.status == "finished":
                    return
                try:
                    await asyncio.wait_for(changed.wait(), timeout=10)
                except TimeoutError:
                    yield ": heartbeat\n\n"

        return StreamingResponse(
            replay(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.post(run + "/approvals/{approval_id}")
    async def approve(
        wid: str, sid: str, rid: str, approval_id: str, body: DecideRequest
    ):
        return service.decide(service.run(wid, sid, rid), approval_id, body.decision)

    @app.post(run + "/stop")
    async def stop(wid: str, sid: str, rid: str):
        return service.stop(service.run(wid, sid, rid))

    @app.post("/v1/shutdown")
    async def shutdown():
        await service.shutdown()
        return {"closed": True}

    return app
