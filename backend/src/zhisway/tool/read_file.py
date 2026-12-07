import asyncio
import codecs
import os
from pathlib import Path
from threading import Event
from typing import BinaryIO

from . import Result, parse_arguments
from .file_state_cache import FileStateCache, FileVersion

MAX_LINES = 2000
MAX_TEXT_BYTES = 256 * 1024
TRUNCATION = "\n[truncated]"


class ReadFileTool:
    category = "read"

    def __init__(
        self, work_dir: Path, *, file_state_cache: FileStateCache | None = None
    ) -> None:
        self._work_dir = work_dir
        self._file_state_cache = file_state_cache

    def name(self) -> str:
        return "read_file"

    def description(self) -> str:
        return "分段读取 UTF-8 文本并显示原始行号，每次最多 2000 行和 256 KiB。"

    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "offset": {
                    "type": "integer",
                    "default": 0,
                    "minimum": 0,
                    "description": "跳过的行数。0 从首行读取。",
                },
                "limit": {
                    "type": "integer",
                    "default": MAX_LINES,
                    "minimum": 1,
                    "maximum": MAX_LINES,
                    "description": "最多读取的行数。",
                },
            },
            "required": ["path"],
        }

    async def execute(self, args: str) -> Result:
        values = parse_arguments(args)
        offset = values.get("offset", 0)
        limit = values.get("limit", MAX_LINES)
        if type(offset) is not int or offset < 0:
            return Result("offset 必须为非负整数", is_error=True)
        if type(limit) is not int or not 1 <= limit <= MAX_LINES:
            return Result(f"limit 必须为 1 到 {MAX_LINES} 的整数", is_error=True)
        path = self._work_dir / values["path"]
        cancelled = Event()
        try:
            result, observed = await asyncio.to_thread(
                _read_path,
                path,
                cancelled,
                offset,
                limit,
                track_version=self._file_state_cache is not None,
            )
        except asyncio.CancelledError:
            cancelled.set()
            raise
        if self._file_state_cache is not None and observed is not None:
            self._file_state_cache.record(*observed)
        return result


def _read_path(
    path: Path, cancelled: Event, offset: int, limit: int, *, track_version: bool
) -> tuple[Result, tuple[Path, FileVersion] | None]:
    if not path.is_file():
        return Result("找不到可读取的文件，或目标是目录", is_error=True), None

    if track_version:
        path = path.resolve(strict=True)
    with path.open("rb") as source:
        version = (
            FileVersion.from_stat(os.fstat(source.fileno())) if track_version else None
        )
        result = _read_numbered(source, cancelled, offset, limit)
        if (
            result.is_error
            or version is None
            or (offset > 0 and not result.file_content)
        ):
            return result, None
        if FileVersion.from_stat(os.fstat(source.fileno())) != version:
            return Result("读取期间文件发生变化，请重新读取", is_error=True), None
        return result, (path, version)


def _read_numbered(
    source: BinaryIO, cancelled: Event, offset: int, limit: int
) -> Result:
    try:
        content = bytearray()
        unnumbered = bytearray()
        truncated = False
        if b"\0" in source.peek(512)[:512]:
            return Result("无法读取二进制文件", is_error=True)
        remaining = offset
        while remaining:
            if cancelled.is_set():
                return Result("工具已取消", is_error=True)
            skipped = source.readline(MAX_TEXT_BYTES)
            if not skipped:
                return Result("", file_content="")
            if skipped.endswith(b"\n"):
                remaining -= 1

        first_line = offset + 1
        for number in range(first_line, first_line + limit):
            if cancelled.is_set():
                return Result("工具已取消", is_error=True)
            raw = source.readline(MAX_TEXT_BYTES + 1 - len(content))
            if not raw:
                break
            if number > first_line:
                content.extend(b"\n")
            unnumbered.extend(raw)
            content.extend(f"{number:6d}\t".encode())
            content.extend(raw.rstrip(b"\r\n"))
            if len(content) > MAX_TEXT_BYTES:
                truncated = True
                break
        else:
            truncated = bool(source.peek(1))
        if truncated:
            used = MAX_TEXT_BYTES - len(TRUNCATION)
            decoder = codecs.getincrementaldecoder("utf-8")()
            return Result(
                decoder.decode(content[:used], final=False) + TRUNCATION,
                file_content=unnumbered[:used].decode("utf-8", errors="ignore"),
            )
        return Result(content.decode("utf-8"), file_content=unnumbered.decode("utf-8"))
    except UnicodeDecodeError:
        return Result("读取范围包含无效的 UTF-8 文本", is_error=True)
