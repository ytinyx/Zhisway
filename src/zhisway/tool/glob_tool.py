import asyncio
from collections.abc import Iterator
from heapq import nsmallest
from pathlib import Path
from threading import Event

from . import SKIP_DIRS, Result, parse_arguments
from .read_file import TRUNCATION

MAX_MATCHES = 100


class GlobTool:
    category = "read"

    def __init__(self, work_dir: Path) -> None:
        self._work_dir = work_dir

    def name(self) -> str:
        return "glob"

    def description(self) -> str:
        return "按路径模式查找文件，支持 ** 递归，最多返回 100 个相对路径。"

    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string", "default": "."},
            },
            "required": ["pattern"],
        }

    async def execute(self, args: str) -> Result:
        values = parse_arguments(args)
        cancelled = Event()
        root = self._work_dir / values.get("path", ".")
        try:
            return await asyncio.to_thread(_find, root, values["pattern"], cancelled)
        except asyncio.CancelledError:
            cancelled.set()
            raise


def matching_files(
    root: Path, pattern: str, cancelled: Event | None = None
) -> Iterator[Path]:
    for path in root.glob(pattern):
        if cancelled is not None and cancelled.is_set():
            return
        if (
            not any(part.casefold() in SKIP_DIRS for part in path.parts)
            and path.is_file()
        ):
            yield path


def _find(root: Path, pattern: str, cancelled: Event) -> Result:
    if not root.is_dir():
        return Result("搜索目录不存在或不可访问", is_error=True)
    try:
        paths = nsmallest(
            MAX_MATCHES + 1,
            (
                path.relative_to(root).as_posix()
                for path in matching_files(root, pattern, cancelled)
            ),
        )
    except (ValueError, NotImplementedError):
        return Result("无效的文件匹配模式", is_error=True)
    if not paths:
        return Result("无匹配")
    text = "\n".join(paths[:MAX_MATCHES])
    return Result(text + TRUNCATION if len(paths) > MAX_MATCHES else text)
