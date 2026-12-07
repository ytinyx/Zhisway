import asyncio
import json
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any, Self, cast

import httpx
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.message import MessageMetadata
from mcp.shared.session import ProgressFnT
from pydantic import (
    BaseModel,
    SkipValidation,
    ValidationError,
    field_validator,
    model_validator,
)

from .. import __version__
from .config import Config, ServerConfig, warn
from .prompts import PromptInfo, discover_prompts, read_prompt
from .tool import (
    Caller,
    InvalidToolSchema,
    McpTool,
    SensitiveToolDefinition,
    validate_tool_definition,
)

CONNECT_TIMEOUT = 30.0
CLOSE_TIMEOUT = 5.0


class _ToolAnnotations(types.ToolAnnotations):
    @field_validator("readOnlyHint", mode="before")
    @classmethod
    def _require_boolean_hint(cls, value: object) -> bool | None:
        return value if isinstance(value, bool) else None


class _DiscoveredTool(types.Tool):
    # Admit the page before checking each input schema in McpTool.
    inputSchema: SkipValidation[dict[str, Any]] | None = None
    annotations: _ToolAnnotations | None = None


class _DiscoveryResult(types.ListToolsResult):
    tools: list[_DiscoveredTool]
    skipped_tools: int = 0

    @model_validator(mode="before")
    @classmethod
    def _validate_tool_metadata(cls, result: object) -> object:
        if not isinstance(result, dict) or not isinstance(
            tools := result.get("tools"), list
        ):
            return result
        valid = []
        for item in tools:
            try:
                valid.append(_DiscoveredTool.model_validate(item))
            except ValidationError:
                continue
        return {**result, "tools": valid, "skipped_tools": len(tools) - len(valid)}


class _DiscoverySession(ClientSession):
    def __init__(
        self, *args: Any, accept_tool: Callable[[types.Tool], bool], **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self._accept_tool = accept_tool

    async def send_request[ResultType: BaseModel](
        self,
        request: types.ClientRequest,
        result_type: type[ResultType],
        request_read_timeout_seconds: timedelta | None = None,
        metadata: MessageMetadata = None,
        progress_callback: ProgressFnT | None = None,
    ) -> ResultType:
        if result_type is types.ListToolsResult:
            # Keep the SDK's pagination and output-schema cache; validate the raw hint
            # before the SDK's normal models can coerce it to a boolean.
            result_type = cast(type[ResultType], _DiscoveryResult)
        result = await super().send_request(
            request,
            result_type,
            request_read_timeout_seconds,
            metadata,
            progress_callback,
        )
        if isinstance(result, _DiscoveryResult):
            result.tools = [tool for tool in result.tools if self._accept_tool(tool)]
        return result


def _accept_tool(server: str, secrets: tuple[str, ...], definition: types.Tool) -> bool:
    try:
        validate_tool_definition(server, definition, secrets)
    except SensitiveToolDefinition:
        warn(f"跳过 {server} 的含凭据工具定义")
    except InvalidToolSchema:
        warn(f"跳过 {server} 的无效工具参数 Schema")
    except ValueError:
        warn(f"跳过 {server} 的无效工具名称")
    else:
        return True
    return False


@asynccontextmanager
async def _transport(config: ServerConfig, work_dir: Path) -> AsyncIterator[tuple]:
    if config.type == "stdio":
        parameters = StdioServerParameters(
            command=config.command, args=config.args, env=config.env, cwd=work_dir
        )
        with open(os.devnull, "w", encoding="utf-8") as errlog:  # noqa: ASYNC230
            async with stdio_client(parameters, errlog=errlog) as streams:
                yield streams
    else:
        async with (
            httpx.AsyncClient(headers=config.headers, follow_redirects=False) as client,
            streamable_http_client(config.url, http_client=client) as (
                read,
                write,
                get_session_id,
            ),
        ):
            expired = asyncio.Event()

            async def observe_response(response: httpx.Response) -> None:
                # Expiration can leave the SDK's local streams open.
                session_id = get_session_id()
                if (
                    session_id
                    and response.status_code == 404
                    and response.request.method in ("POST", "GET")
                    and response.request.headers.get("Mcp-Session-Id") == session_id
                ):
                    expired.set()

            client.event_hooks["response"].append(observe_response)
            yield read, write, expired.is_set


def _streams_ended(read: object, write: object) -> bool:
    return (
        isinstance(read, MemoryObjectReceiveStream)
        and read.statistics().open_send_streams == 0
    ) or (
        isinstance(write, MemoryObjectSendStream)
        and write.statistics().open_receive_streams == 0
    )


def _fingerprint(model: BaseModel) -> str:
    return json.dumps(
        model.model_dump(mode="json", by_alias=True, exclude_none=True), sort_keys=True
    )


@dataclass(frozen=True)
class _Identity:
    protocol: str
    server: str
    tools: dict[str, str]


@dataclass
class _Discovery:
    session: Caller
    identity: _Identity | None
    tools: list[McpTool]
    ended: Callable[[], bool]
    can_prompt: bool = False
    prompts: tuple[PromptInfo, ...] = ()


@dataclass
class _Connection:
    owner: asyncio.Task[None]
    ready: asyncio.Future[_Discovery | None]
    stop: asyncio.Event

    def active_session(self) -> Caller | None:
        if not self.ready.done() or self.stop.is_set() or self.owner.done():
            return None
        discovered = self.ready.result()
        return discovered.session if discovered and not discovered.ended() else None

    def close(self) -> None:
        self.stop.set()
        if not self.ready.done():
            self.ready.set_result(None)
            if not self.owner.cancelling():
                self.owner.cancel()


@dataclass
class _RegisteredServer:
    config: ServerConfig
    connection: _Connection
    identity: _Identity | None = None
    reconnecting: asyncio.Task[None] | None = None
    can_prompt: bool = False


@dataclass(frozen=True)
class ServerStatus:
    name: str
    state: str
    discovered: int
    tools: tuple[str, ...]


@dataclass(frozen=True)
class _ManagedCaller:
    manager: "Manager"
    server: str

    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> types.CallToolResult:
        session = await self.manager._session_for(self.server)
        # Once handed to the SDK, delivery can be uncertain.
        return await session.call_tool(name, arguments)


class Manager:
    def __init__(self, config: Config, work_dir: Path) -> None:
        self._config = config
        self._work_dir = work_dir
        self._closed = False
        self._servers: dict[str, _RegisteredServer] = {}
        self._tools: dict[str, McpTool] = {}

    async def __aenter__(self) -> Self:
        try:
            await self._connect()
        except (Exception, asyncio.CancelledError):
            await self.aclose()
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    def tools(self) -> list[McpTool]:
        return [self._tools[name] for name in sorted(self._tools)]

    def prompts(self) -> tuple[PromptInfo, ...]:
        return tuple(
            prompt
            for name in sorted(self._servers)
            for connection in (self._servers[name].connection,)
            if connection.active_session() is not None
            for discovered in (connection.ready.result(),)
            if discovered is not None
            for prompt in discovered.prompts
        )

    async def refresh_prompts(self) -> None:
        async def refresh(name: str, server: _RegisteredServer) -> None:
            try:
                async with asyncio.timeout(10):
                    session = await self._session_for(name)
                    discovered = server.connection.ready.result()
                    if discovered is not None and isinstance(session, ClientSession):
                        discovered.prompts = await discover_prompts(
                            session,
                            name,
                            server_secrets(server.config),
                        )
            except Exception:  # noqa: BLE001
                if server.connection.ready.done():
                    discovered = server.connection.ready.result()
                    if discovered is not None:
                        discovered.prompts = ()
                warn(f"{name} 无法刷新 MCP 提示词")

        await asyncio.gather(
            *(
                refresh(name, server)
                for name, server in self._servers.items()
                if server.can_prompt
            )
        )

    async def get_prompt(self, info: PromptInfo, args: dict[str, str]) -> str:
        async with asyncio.timeout(10):
            session = await self._session_for(info.server)
            if not isinstance(session, ClientSession) or info not in self.prompts():
                raise ConnectionError("MCP 提示词已变化或失联，请重载后重试")
            return await read_prompt(session, info, args)

    def status(self) -> tuple[ServerStatus, ...]:
        statuses = []
        for name in sorted(self._config.servers):
            server = self._servers.get(name)
            state = "未连接"
            discovered = None
            if server is not None:
                connection = server.connection
                if server.reconnecting is not None and not server.reconnecting.done():
                    state = "重连中"
                elif not self._closed and connection.active_session() is not None:
                    state = "已连接"
                if connection.ready.done() and not connection.ready.cancelled():
                    discovered = connection.ready.result()
            tools = (
                tuple(tool.name() for tool in discovered.tools)
                if discovered is not None
                else ()
            )
            statuses.append(ServerStatus(name, state, len(tools), tools))
        return tuple(statuses)

    def _start_connection(
        self, name: str, config: ServerConfig, identity: _Identity | None = None
    ) -> _Connection:
        ready = asyncio.get_running_loop().create_future()
        stop = asyncio.Event()
        owner = asyncio.create_task(
            self._serve(name, config, ready, stop, identity), name=f"mcp:{name}"
        )
        return _Connection(owner, ready, stop)

    async def _connect(self) -> None:
        if self._closed:
            return
        for name, server in self._config.servers.items():
            config = deepcopy(server)
            self._servers[name] = _RegisteredServer(
                config, self._start_connection(name, config)
            )
        if not self._servers:
            return

        done, _ = await asyncio.wait(
            [server.connection.ready for server in self._servers.values()],
            timeout=CONNECT_TIMEOUT,
        )
        conflicts: set[str] = set()
        for name, server in sorted(self._servers.items()):
            ready = server.connection.ready
            if ready not in done:
                warn(f"{name} 连接超时")
                server.connection.close()
                continue

            discovered = ready.result()
            if discovered is None:
                continue
            server.identity = discovered.identity
            server.can_prompt = discovered.can_prompt
            warn(f"{name} 已连接，发现 {len(discovered.tools)} 项工具")
            for tool in discovered.tools:
                full_name = tool.name()
                if full_name in conflicts:
                    continue
                if full_name in self._tools:
                    warn("跳过来自不同服务的同名 MCP 工具")
                    conflicts.add(full_name)
                    del self._tools[full_name]
                else:
                    self._tools[full_name] = tool

    async def _session_for(self, name: str) -> Caller:
        server = self._servers.get(name)
        if self._closed or server is None:
            raise ConnectionError("MCP 服务已关闭")
        pending = server.reconnecting
        if pending is None or pending.done():
            session = server.connection.active_session()
            if session is not None:
                return session
            if server.identity is None:
                raise ConnectionError("MCP 服务身份不可用")
            pending = asyncio.create_task(self._reconnect(name, server))
            server.reconnecting = pending
        await asyncio.shield(pending)
        session = server.connection.active_session()
        if session is None or self._closed:
            raise ConnectionError("MCP 服务重连失败")
        return session

    async def _reconnect(self, name: str, server: _RegisteredServer) -> None:
        previous = server.connection
        previous.close()
        done, _ = await asyncio.wait((previous.owner,), timeout=CLOSE_TIMEOUT)
        if not done:
            if not previous.owner.cancelling():
                previous.owner.cancel()
            warn(f"{name} 的原会话收尾超时")
            return
        if self._closed:
            return

        connection = self._start_connection(name, server.config, server.identity)
        server.connection = connection
        done, _ = await asyncio.wait((connection.ready,), timeout=CONNECT_TIMEOUT)
        if not done:
            connection.close()
            warn(f"{name} 重连超时")

    async def _serve(
        self,
        name: str,
        config: ServerConfig,
        ready: asyncio.Future[_Discovery | None],
        stop: asyncio.Event,
        identity: _Identity | None,
    ) -> None:
        failure = "无法建立传输"
        try:
            secrets = server_secrets(config)
            async with (
                _transport(config, self._work_dir) as streams,
                _DiscoverySession(
                    *streams[:2],
                    accept_tool=partial(_accept_tool, name, secrets),
                    client_info=types.Implementation(
                        name="zhisway", version=__version__
                    ),
                ) as session,
            ):
                failure = "无法初始化会话"
                handshake = await session.initialize()
                capabilities = getattr(handshake, "capabilities", None)
                failure = "无法发现工具"
                caller = _ManagedCaller(self, name)
                tools: dict[str, McpTool] = {}
                fingerprints: dict[str, str] = {}
                seen = set()
                cursor = None
                while (
                    capabilities is None
                    or getattr(capabilities, "tools", None) is not None
                ):
                    page = await session.list_tools(cursor=cursor)
                    if isinstance(page, _DiscoveryResult) and page.skipped_tools:
                        warn(f"跳过 {name} 的 {page.skipped_tools} 项格式无效工具")
                    for definition in page.tools:
                        tool = McpTool(name, definition, caller, secrets)
                        if tool.name() in tools:
                            warn(f"{name} 的同名工具保留最后一项")
                        tools[tool.name()] = tool
                        fingerprints[tool.name()] = _fingerprint(definition)
                    cursor = page.nextCursor
                    if not cursor:
                        break
                    if cursor in seen:
                        raise ValueError("MCP 工具分页重复")
                    seen.add(cursor)
                can_prompt = getattr(capabilities, "prompts", None) is not None
                prompts = ()
                if can_prompt:
                    try:
                        async with asyncio.timeout(5):
                            prompts = await discover_prompts(session, name, secrets)
                    except Exception:  # noqa: BLE001
                        warn(f"{name} 无法发现 MCP 提示词")
                if ready.done():
                    return
                discovered_identity = (
                    _Identity(
                        handshake.protocolVersion,
                        _fingerprint(handshake.serverInfo),
                        fingerprints,
                    )
                    if handshake is not None
                    else None
                )
                if identity is not None and discovered_identity != identity:
                    warn(f"{name} 重连后的服务身份或工具定义已变化")
                    ready.set_result(None)
                    return
                failure = "连接已中断"
                read, write, *ended = streams
                ready.set_result(
                    _Discovery(
                        session,
                        discovered_identity,
                        list(tools.values()),
                        lambda: (
                            _streams_ended(read, write)
                            or any(check() for check in ended)
                        ),
                        can_prompt,
                        prompts,
                    )
                )
                await stop.wait()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            warn(f"{name} {failure}")
        finally:
            if not ready.done():
                ready.set_result(None)

    async def aclose(self) -> None:
        self._tools.clear()
        self._closed = True
        servers, self._servers = self._servers, {}
        owners = set()
        for server in servers.values():
            server.connection.close()
            owners.add(server.connection.owner)
            if server.reconnecting is not None:
                owners.add(server.reconnecting)
        if not owners:
            return
        _, pending = await asyncio.wait(owners, timeout=CLOSE_TIMEOUT)
        if pending:
            warn("服务收尾已达时间上限")
            for task in pending:
                if not task.cancelling():
                    task.cancel()


def server_secrets(config: ServerConfig) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                value
                for value in (
                    *config.secrets,
                    *config.env.values(),
                    *config.headers.values(),
                )
                if value
            },
            key=lambda value: (-len(value), value),
        )
    )
