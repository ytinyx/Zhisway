import json
from dataclasses import asdict

from ..llm import ToolDefinition
from .state import FILE_TRUNCATION, FileReadRecord

BOUNDARY_NOTICE = (
    "上文是历史纪要。需要文件内容、错误原文或用户原话时，"
    "有对应文件或溢写路径请用 read_file 重读；无法确认时请核对近期问答或向用户确认。"
)


def render_file_block(files: list[FileReadRecord], max_bytes: int) -> str:
    blocks = []
    marker_bytes = len(FILE_TRUNCATION.encode("utf-8"))
    for item in files:
        heading = (
            f"### {item.path}（{item.timestamp}，从第 {item.start_line} 行起的快照）\n"
        )
        available = max_bytes - len(heading.encode("utf-8")) - (2 if blocks else 0)
        content = item.content.encode("utf-8")
        if len(content) > available:
            if available >= marker_bytes:
                head = content[: available - marker_bytes].decode(
                    "utf-8", errors="ignore"
                )
                blocks.append(heading + head + FILE_TRUNCATION)
            break
        blocks.append(heading + item.content)
        max_bytes = available - len(content)
    if blocks:
        return "\n\n".join(blocks)
    note = "剩余上下文不足，已省略文件快照。" if files else "本会话暂无文件快照。"
    return note if len(note.encode("utf-8")) <= max_bytes else ""


def render_tools_block(tools: list[ToolDefinition]) -> str:
    return json.dumps([asdict(tool) for tool in tools], ensure_ascii=False)


def build_recovery_attachment(
    files: list[FileReadRecord], tools: list[ToolDefinition], max_bytes: int
) -> str:
    heading = "## 最近读取的文件\n"
    boundary = f"## 摘要边界\n{BOUNDARY_NOTICE}"
    tool_blocks = (
        render_tools_block(tools),
        json.dumps([tool.name for tool in tools], ensure_ascii=False),
    )
    for tool_block in tool_blocks:
        suffix = f"\n\n## 当前可用工具\n{tool_block}\n\n{boundary}"
        file_budget = max_bytes - len((heading + suffix).encode("utf-8"))
        if file_budget >= 0:
            return heading + render_file_block(files, file_budget) + suffix
    return boundary if len(boundary.encode("utf-8")) <= max_bytes else ""
