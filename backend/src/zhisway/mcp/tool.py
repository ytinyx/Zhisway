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


class InvalidToolSchema(ValueError):
    """A remote input schema is unsuitable for local parameter checks."""


class SensitiveToolDefinition(ValueError):
    """A remote tool name or parameter schema contains configured credentials."""


def _has_credentials(value: object, secrets: tuple[str, ...]) -> bool:
    if isinstance(value, str):
        return any(secret and secret in value for secret in secrets)
    if isinstance(value, dict):
        return any(
            _has_credentials(key, secrets) or _has_credentials(item, secrets)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_has_credentials(item, secrets) for item in value)
    return False


def _input_schema(schema: object) -> dict[str, Any]:
    if not isinstance(schema, dict):
        raise InvalidToolSchema("inputSchema 必须为对象")

    required = schema.get("required", [])
    if not isinstance(required, list) or not all(
        isinstance(key, str) for key in required
    ):
        raise InvalidToolSchema("required 必须为字符串列表")

    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        raise InvalidToolSchema("properties 必须为对象")
    for shape in properties.values():
        if isinstance(shape, bool):
            continue
        if not isinstance(shape, dict):
            raise InvalidToolSchema("字段 Schema 必须为对象或布尔值")
        minimum = shape.get("minLength", 0)
        if (
            isinstance(minimum, bool)
            or not isinstance(minimum, (int, float))
            or minimum < 0
            or (isinstance(minimum, float) and not minimum.is_integer())
        ):
            raise InvalidToolSchema("minLength 必须为非负整数")

    return schema or {"type": "object"}


def validate_tool_definition(
    server: str, definition: types.Tool, secrets: tuple[str, ...]
) -> tuple[str, dict[str, Any]]:
    name = f"mcp__{server}__{definition.name}"
    if not _API_NAME.fullmatch(name) or not definition.name:
        raise ValueError("MCP 工具名称超出模型协议的限制")
    schema = _input_schema(definition.inputSchema)
    if secrets and (
        _has_credentials(definition.name, secrets) or _has_credentials(schema, secrets)
    ):
        raise SensitiveToolDefinition("MCP 工具定义含有已配置的凭据")
    return name, schema


class McpTool:
    def __init__(
        self,
        server: str,
        definition: types.Tool,
        session: Caller,
        secrets: tuple[str, ...] = (),
    ) -> None:
        self._name, self._schema = validate_tool_definition(server, definition, secrets)
        self._remote = definition.name
        self._server = server
        self._description = mask_credentials(
            definition.description or f"{server} 服务提供的 {definition.name} 工具",
            secrets,
        )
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
