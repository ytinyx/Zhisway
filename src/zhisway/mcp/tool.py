import asyncio
import re
from typing import Any, Literal, Protocol

from mcp import types

from ..llm import mask_credentials
from ..tool import Registry, Result, parse_arguments
from .config import warn

CALL_TIMEOUT = 30.0
MAX_TEXT_BYTES = 256 * 1024
_API_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


class Caller(Protocol):
    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> types.CallToolResult: ...


class McpTool:
    def __init__(
        self,
        server: str,
        definition: types.Tool,
        session: Caller,
        secrets: tuple[str, ...] = (),
    ) -> None:
        self._name = f"mcp__{server}__{definition.name}"
        if not _API_NAME.fullmatch(self._name) or not definition.name:
            raise ValueError("MCP 工具名称超出模型协议的限制")
        self._remote = definition.name
        self._server = server
        self._description = mask_credentials(
            definition.description or f"{server} 服务提供的 {definition.name} 工具",
            secrets,
        )
        self._schema = definition.inputSchema or {"type": "object"}
        self._session = session
        self._secrets = secrets
        self._warned_non_text = False
        self.category: Literal["read", "command"] = (
            "read"
            if definition.annotations is not None
            and definition.annotations.readOnlyHint is True
            else "command"
        )

    def name(self) -> str:
        return self._name

    @property
    def server(self) -> str:
        return self._server

    def description(self) -> str:
        return self._description

    def parameters(self) -> dict[str, Any]:
        return self._schema

    async def execute(self, args: str) -> Result:
        try:
            values = parse_arguments(args)
        except (TypeError, ValueError):
            return Result("工具参数必须是有效的 JSON 对象", is_error=True)
        try:
            reply = await asyncio.wait_for(
                self._session.call_tool(self._remote, values), CALL_TIMEOUT
            )
        except TimeoutError:
            return Result(f"MCP 工具调用超时（{CALL_TIMEOUT:g} 秒）", is_error=True)
        except Exception:  # noqa: BLE001
            return Result("MCP 服务调用失败", is_error=True)

        if not self._warned_non_text and any(
            not isinstance(block, types.TextContent) for block in reply.content
        ):
            self._warned_non_text = True
            warn(f"{self._server} 的工具含有已跳过的非文本结果")
        text = "\n".join(
            block.text
            for block in reply.content
            if isinstance(block, types.TextContent)
        )
        text = mask_credentials(text, self._secrets)
        data = text.encode("utf-8", errors="replace")
        if len(data) > MAX_TEXT_BYTES:
            marker = "\n[truncated]"
            text = (
                data[: MAX_TEXT_BYTES - len(marker)].decode("utf-8", errors="ignore")
                + marker
            )
        if not text:
            text = "MCP 服务返回错误" if reply.isError else "MCP 服务未返回文本"
        return Result(text, is_error=bool(reply.isError))


def registered_server(registry: Registry, name: str) -> str | None:
    tool = registry.get(name)
    return tool.server if isinstance(tool, McpTool) else None
