import os
import re
from copy import deepcopy
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..llm import ROLE_TOOL, Message, ToolResult
from .const import (
    MESSAGE_AGGREGATE_LIMIT,
    PREVIEW_MAX_BYTES,
    PREVIEW_MAX_LINES,
    SINGLE_RESULT_LIMIT,
)
from .state import ContentReplacementState, SessionContext

_TOOL_ID = re.compile(r"[A-Za-z0-9_-]{1,180}")
_DEVICE_NAME = re.compile(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9]", re.IGNORECASE)


def spill_single(session: SessionContext, tool_use_id: str, content: str) -> Path:
    if not _TOOL_ID.fullmatch(tool_use_id) or _DEVICE_NAME.fullmatch(tool_use_id):
        raise OSError("工具调用 ID 不能作为文件名")
    parent = session.ensure_spill_dir()
    destination = parent / tool_use_id
    if destination.is_symlink():
        raise PermissionError("工具结果路径不是普通文件")
    data = content.encode("utf-8")
    if destination.is_file():
        if destination.read_bytes() != data:
            raise OSError("工具结果文件已存在且内容不符")
        return destination
    temp = None
    try:
        with NamedTemporaryFile(dir=parent, delete=False) as file:
            temp = Path(file.name)
            file.write(data)
        os.replace(temp, destination)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return destination


def build_preview(content: str, size: int, path: str) -> str:
    head = "".join(content.splitlines(keepends=True)[:PREVIEW_MAX_LINES])
    head = head.encode("utf-8")[:PREVIEW_MAX_BYTES].decode("utf-8", errors="ignore")
    return (
        f"[工具结果共 {size} 字节，原文保存到 {path}]\n"
        "需要完整内容时请用 read_file 读取该路径。\n\n"
        f"{head}"
    )


def _process_results(
    results: list[ToolResult],
    state: ContentReplacementState,
    session: SessionContext,
) -> None:
    candidates = []
    for item in results:
        if item.tool_call_id in state.seen_ids:
            item.content = state.replacements.get(item.tool_call_id, item.content)
        else:
            candidates.append((len(item.content.encode("utf-8")), item))
    candidates.sort(key=lambda entry: entry[0], reverse=True)
    remaining = sum(size for size, _ in candidates if size <= SINGLE_RESULT_LIMIT)
    for size, item in candidates:
        key = item.tool_call_id
        if key in state.seen_ids:
            item.content = state.replacements.get(key, item.content)
            continue
        if size > SINGLE_RESULT_LIMIT or remaining > MESSAGE_AGGREGATE_LIMIT:
            try:
                path = spill_single(session, key, item.content)
            except (OSError, RuntimeError):
                continue
            relative = path.relative_to(session.work_dir).as_posix()
            item.content = build_preview(item.content, size, relative)
            state.replacements[key] = item.content
            if size <= SINGLE_RESULT_LIMIT:
                remaining -= size
        state.seen_ids.add(key)


def offload_and_snip(
    messages: list[Message], state: ContentReplacementState, session: SessionContext
) -> list[Message]:
    out = deepcopy(messages)
    with state.lock:
        for message in out:
            if message.role == ROLE_TOOL:
                _process_results(message.tool_results, state, session)
    return out
