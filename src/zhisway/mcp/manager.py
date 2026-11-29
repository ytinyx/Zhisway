import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Self

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from .config import Config, ServerConfig, warn
from .tool import McpTool

CONNECT_TIMEOUT = 30.0
CLOSE_TIMEOUT = 5.0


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
        pending = {}
        for name, server in self._config.servers.items():
            ready = loop.create_future()
            pending[name] = ready
            self._owners[name] = asyncio.create_task(
                self._serve(name, server, ready), name=f"mcp:{name}"
            )
        if not pending:
            return
        await asyncio.wait(pending.values(), timeout=CONNECT_TIMEOUT)
        expired = []
        for name, ready in sorted(pending.items()):
            if not ready.done():
                warn(f"{name} 连接超时")
                task = self._owners[name]
                task.cancel()
                expired.append(task)
                continue
            for tool in ready.result():
                if tool.name() in self._tools:
                    warn(f"跳过 {name} 的同名工具")
                else:
                    self._tools[tool.name()] = tool
        if expired:
            await self._join(expired)

    async def _serve(
        self,
        name: str,
        config: ServerConfig,
        ready: asyncio.Future[list[McpTool]],
    ) -> None:
        try:
            async with (
                _transport(config, self._work_dir) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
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
                tools = []
                seen = set()
                cursor = None
                while True:
                    page = await session.list_tools(cursor=cursor)
                    for definition in page.tools:
                        try:
                            tools.append(McpTool(name, definition, session, secrets))
                        except ValueError:
                            warn(f"跳过 {name} 的无效工具名称")
                    cursor = page.nextCursor
                    if not cursor:
                        break
                    if cursor in seen:
                        raise ValueError("MCP 工具分页重复")
                    seen.add(cursor)
                ready.set_result(tools)
                await self._close.wait()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            warn(f"{name} 无法连接或连接已中断")
            if not ready.done():
                ready.set_result([])

    async def _join(self, tasks: list[asyncio.Task[None]]) -> None:
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=CLOSE_TIMEOUT)
        for task in pending:
            task.cancel()
        if pending:
            warn("服务收尾已达时间上限")
        await asyncio.gather(*tasks, return_exceptions=True)

    async def aclose(self) -> None:
        self._tools.clear()
        self._close.set()
        owners = list(self._owners.values())
        self._owners.clear()
        await self._join(owners)
