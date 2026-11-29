import json
from dataclasses import asdict

from ..llm import ToolDefinition
from .state import FileReadRecord

BOUNDARY_NOTICE = (
    "上文是历史纪要。需要文件内容、错误原文或用户原话时，"
    "有对应文件或溢写路径请用 read_file 重读；无法确认时请核对近期问答或向用户确认。"
)


def render_file_block(files: list[FileReadRecord]) -> str:
    if not files:
        return "本会话暂无文件快照。"
    return "\n\n".join(
        f"### {item.path}（{item.timestamp}）\n{item.content}" for item in files
    )


def render_tools_block(tools: list[ToolDefinition]) -> str:
    return json.dumps([asdict(tool) for tool in tools], ensure_ascii=False)


def build_recovery_attachment(
    files: list[FileReadRecord], tools: list[ToolDefinition]
) -> str:
    return (
        f"## 最近读取的文件\n{render_file_block(files)}\n\n"
        f"## 当前可用工具\n{render_tools_block(tools)}\n\n"
        f"## 摘要边界\n{BOUNDARY_NOTICE}"
    )
