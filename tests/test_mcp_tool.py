import asyncio

import pytest
from mcp.shared.exceptions import McpError
from mcp.types import (
    CallToolResult,
    ErrorData,
    ImageContent,
    TextContent,
    Tool,
    ToolAnnotations,
)

from zhisway.mcp.tool import McpTool


def described(name="qinghe", *, readonly=True):
    return Tool(
        name=name,
        inputSchema={"type": "object", "properties": {"query": {"type": "string"}}},
        annotations=ToolAnnotations(readOnlyHint=readonly),
    )


class Remote:
    def __init__(self, *, fail=False, wait=False):
        self.fail = fail
        self.wait = wait
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.wait:
            await asyncio.sleep(10)
        return CallToolResult(
            content=[
                TextContent(type="text", text=text) for text in ("青禾", "MCPKEY")
            ],
            isError=self.fail,
        )


def test_remote_tools_publish_schema_annotation_and_names():
    remote = Remote()
    definition = described()
    tool = McpTool("local", definition, remote, ("MCPKEY",))
    assert tool.name() == "mcp__local__qinghe"
    assert "local" in tool.description()
    assert tool.parameters() == definition.inputSchema
    assert tool.category == "read"
    result = asyncio.run(tool.execute('{"query":"代号"}'))
    assert "青禾" in result.content and "MCPKEY" not in result.content
    assert not result.is_error
    assert remote.calls == [("qinghe", {"query": "代号"})]

    tool = McpTool("local", described(readonly=False), Remote(fail=True))
    assert tool.category == "command"
    assert asyncio.run(tool.execute("{}")).is_error
    with pytest.raises(ValueError, match="工具名称"):
        McpTool("local", described("x" * 65), remote)


def test_timeout_and_bad_arguments_are_tool_errors(monkeypatch):
    from zhisway.mcp import tool as wrapper

    monkeypatch.setattr(wrapper, "CALL_TIMEOUT", 0.01)
    remote = Remote(wait=True)
    tool = McpTool("local", described(), remote)
    assert asyncio.run(tool.execute("[]")).is_error
    assert remote.calls == []
    result = asyncio.run(tool.execute("{}"))
    assert result.is_error and "超时" in result.content


def test_empty_remote_input_schema_becomes_an_object():
    tool = McpTool("local", Tool(name="qinghe", inputSchema={}), Remote())

    assert tool.parameters() == {"type": "object"}


def test_mixed_remote_content_keeps_text_order_and_warns_once(capsys):
    class MixedRemote:
        async def call_tool(self, _name, _arguments):
            return CallToolResult(
                content=[
                    TextContent(type="text", text="第一行"),
                    ImageContent(type="image", data="AA==", mimeType="image/png"),
                    TextContent(type="text", text="第二行"),
                ],
                structuredContent={"omitted": "此处不回灌"},
            )

    tool = McpTool("local", described(), MixedRemote())
    for _ in range(2):
        result = asyncio.run(tool.execute("{}"))
        assert not result.is_error and result.content == "第一行\n第二行"

    warning_lines = capsys.readouterr().err.splitlines()
    assert len(warning_lines) == 1
    assert "local" in warning_lines[0] and "非文本" in warning_lines[0]


def test_mcp_protocol_exception_becomes_a_safe_tool_error(capsys):
    class FailingRemote:
        async def call_tool(self, _name, _arguments):
            raise McpError(ErrorData(code=-32603, message="MCP-PRIVATE-PLACEHOLDER"))

    result = asyncio.run(McpTool("local", described(), FailingRemote()).execute("{}"))

    assert result.is_error and "MCP 服务调用失败" in result.content
    assert "MCP-PRIVATE-PLACEHOLDER" not in result.content + capsys.readouterr().err
