import asyncio
import codecs
from pathlib import Path
from threading import Event

from . import Result, parse_arguments

MAX_LINES = 2000
MAX_TEXT_BYTES = 256 * 1024
TRUNCATION = "\n[truncated]"


class ReadFileTool:
    category = "read"

    def __init__(self, work_dir: Path) -> None:
        self._work_dir = work_dir

    def name(self) -> str:
        return "read_file"

    def description(self) -> str:
        return "读取 UTF-8 文本并显示行号，最多 2000 行和 256 KiB。"

    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        }

    async def execute(self, args: str) -> Result:
        path = self._work_dir / parse_arguments(args)["path"]
        cancelled = Event()
        try:
            return await asyncio.to_thread(_read_numbered, path, cancelled)
        except asyncio.CancelledError:
            cancelled.set()
            raise


def _read_numbered(path: Path, cancelled: Event) -> Result:
    if not path.is_file():
        return Result("找不到可读取的文件，或目标是目录", is_error=True)

    try:
        content = bytearray()
        unnumbered = bytearray()
        truncated = False
        with path.open("rb") as source:
            if b"\0" in source.peek(512)[:512]:
                return Result("无法读取二进制文件", is_error=True)
            for number in range(1, MAX_LINES + 1):
                if cancelled.is_set():
                    return Result("工具已取消", is_error=True)
                raw = source.readline(MAX_TEXT_BYTES + 1 - len(content))
                if not raw:
                    break
                if number > 1:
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
