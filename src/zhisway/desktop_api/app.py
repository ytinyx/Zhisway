import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    field_validator,
)

from ..permission import parse_mode
from ..session.presentation import validate_title
from .model_providers import (
    CatalogError,
    DefaultModel,
    DiscoverModelsInput,
    ModelProviders,
    ProviderInput,
)
from .service import DesktopService, RequestError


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
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    mode: Literal["default", "acceptEdits", "plan", "bypassPermissions"] = "default"
    use_original: bool = False
    discard_unsaved: bool = False

    @field_validator("text")
    @classmethod
    def nonblank(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("消息不能为空")
        return text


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


def create_app(token: str, *, profile_dir: Path | None = None) -> FastAPI:
    if not token:
        raise ValueError("需要本机服务凭据")
    catalog = ModelProviders(profile_dir)
    service = DesktopService(catalog=catalog)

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
    async def request_error(_request, error: RequestError | CatalogError):
        return JSONResponse(
            {"code": error.code, "message": error.message}, error.status
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, _error):
        return JSONResponse({"code": "invalid_input", "message": "请求参数无效。"}, 422)

    workspace = "/v1/workspaces/{wid}"
    session = workspace + "/sessions/{sid}"
    run = session + "/runs/{rid}"
    providers = "/v1/model-providers"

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
        return catalog.put(body)

    @app.post(providers + "/discover")
    async def discover_models(body: DiscoverModelsInput):
        return await catalog.discover(body)

    @app.put(providers + "/default")
    async def default_model(body: DefaultModel):
        return catalog.set_default(body)

    @app.patch(providers + "/{provider_id}")
    async def update_provider(provider_id: str, body: ProviderInput):
        return catalog.put(body, provider_id)

    @app.delete(providers + "/{provider_id}")
    async def remove_provider(provider_id: str):
        return catalog.delete(provider_id)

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

    @app.get(workspace + "/sessions")
    async def sessions(wid: str, archived: bool = False):
        return await service.sessions(wid, archived=archived)

    @app.post(workspace + "/sessions")
    async def create(wid: str, body: KeyedRequest):
        return service.create(wid, body.request_id)

    @app.get(session)
    async def read(wid: str, sid: str):
        return service.session(wid, sid)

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
