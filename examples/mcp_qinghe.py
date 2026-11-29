from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

server = FastMCP("qinghe")


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def qinghe() -> str:
    """返回用于验收的固定代号。"""
    return "代号=青禾"


if __name__ == "__main__":
    server.run(transport="stdio")
