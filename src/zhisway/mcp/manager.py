import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Self, cast

import httpx
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.message import MessageMetadata
from mcp.shared.session import ProgressFnT
from pydantic import BaseModel, SkipValidation, field_validator

from .. import __version__
from .config import Config, ServerConfig, warn
from .tool import InvalidToolSchema, McpTool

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


class _DiscoverySession(ClientSession):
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
        return await super().send_request(
            request,
            result_type,
            request_read_timeout_seconds,
            metadata,
            progress_callback,
        )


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
            streamable_http_client(config.url, http_client=client) as (read, write, _),
        ):
            yield read, write


class Manager:
    def __init__(self, config: Config, work_dir: Path) -> None:
        self._config = config
        self._work_dir = work_dir
        self._close = asyncio.Event()
        self._owners: dict[str, asyncio.Task[None]] = {}
        self._readiness: dict[str, asyncio.Future[list[McpTool] | None]] = {}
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

    async def _connect(self) -> None:
        loop = asyncio.get_running_loop()
        for name, server in self._config.servers.items():
            ready = loop.create_future()
            self._readiness[name] = ready
            self._owners[name] = asyncio.create_task(
                self._serve(name, server, ready), name=f"mcp:{name}"
            )
        if not self._readiness:
            return

        done, _ = await asyncio.wait(self._readiness.values(), timeout=CONNECT_TIMEOUT)
        conflicts: set[str] = set()
        for name, ready in sorted(self._readiness.items()):
            if ready not in done:
                warn(f"{name} 连接超时")
                self._owners[name].cancel()
                continue

            tools = ready.result()
            if tools is None:
                continue
            warn(f"{name} 已连接，发现 {len(tools)} 项工具")
            for tool in tools:
                full_name = tool.name()
                if full_name in conflicts:
                    continue
                if full_name in self._tools:
                    warn("跳过来自不同服务的同名 MCP 工具")
                    conflicts.add(full_name)
                    del self._tools[full_name]
                else:
                    self._tools[full_name] = tool

    async def _serve(
        self,
        name: str,
        config: ServerConfig,
        ready: asyncio.Future[list[McpTool] | None],
    ) -> None:
        failure = "无法建立传输"
        try:
            async with (
                _transport(config, self._work_dir) as (read, write),
                _DiscoverySession(
                    read,
                    write,
                    client_info=types.Implementation(
                        name="zhisway", version=__version__
                    ),
                ) as session,
            ):
                failure = "无法初始化会话"
                await session.initialize()
                failure = "无法发现工具"
                secrets = tuple(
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
                        key=len,
                        reverse=True,
                    )
                )
                tools: dict[str, McpTool] = {}
                seen = set()
                cursor = None
                while True:
                    page = await session.list_tools(cursor=cursor)
                    for definition in page.tools:
                        try:
                            tool = McpTool(name, definition, session, secrets)
                        except InvalidToolSchema:
                            warn(f"跳过 {name} 的无效工具参数 Schema")
                            continue
                        except ValueError:
                            warn(f"跳过 {name} 的无效工具名称")
                            continue
                        if tool.name() in tools:
                            warn(f"{name} 的同名工具保留最后一项")
                        tools[tool.name()] = tool
                    cursor = page.nextCursor
                    if not cursor:
                        break
                    if cursor in seen:
                        raise ValueError("MCP 工具分页重复")
                    seen.add(cursor)
                failure = "连接已中断"
                ready.set_result(list(tools.values()))
                await self._close.wait()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            warn(f"{name} {failure}")
            if not ready.done():
                ready.set_result(None)

    async def aclose(self) -> None:
        self._tools.clear()
        self._close.set()
        owners, self._owners = self._owners, {}
        readiness, self._readiness = self._readiness, {}
        if not owners:
            return
        for name, task in owners.items():
            if not readiness[name].done() and not task.cancelling():
                task.cancel()
        _, pending = await asyncio.wait(owners.values(), timeout=CLOSE_TIMEOUT)
        if pending:
            warn("服务收尾已达时间上限")
            for task in pending:
                if not task.cancelling():
                    task.cancel()
