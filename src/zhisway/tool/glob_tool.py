import asyncio
import os
from collections.abc import Iterator
from fnmatch import fnmatch
from heapq import nsmallest
from pathlib import Path
from threading import Event

from ..permission.sandbox import project_target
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
            return await asyncio.to_thread(
                _find, root, values["pattern"], cancelled, self._work_dir
            )
        except asyncio.CancelledError:
            cancelled.set()
            raise


def matching_files(
    root: Path,
    pattern: str,
    cancelled: Event | None = None,
    *,
    project_root: Path | None = None,
) -> Iterator[Path]:
    mask = Path(pattern)
    if mask.anchor or not pattern:
        raise ValueError("文件匹配模式必须是相对模式")
    if any(part.casefold() in SKIP_DIRS for part in root.parts):
        return
    parts: list[str] = []
    for part in mask.parts:
        if part == "**" and parts and parts[-1] == "**":
            continue
        parts.append(part)
    boundary = project_root.resolve() if project_root is not None else None

    def stopped() -> bool:
        return cancelled is not None and cancelled.is_set()

    def walk(directory: Path, index: int) -> Iterator[Path]:
        if stopped():
            return
        if boundary is not None and project_target(boundary, str(directory)) is None:
            return
        if index == len(parts):
            if directory.is_file():
                yield directory
            return
        part = parts[index]
        if part == "..":
            yield from walk(directory / "..", index + 1)
            return
        if part == "**":
            yield from walk(directory, index + 1)
        if stopped():
            return
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if stopped():
                        return
                    if entry.name.casefold() in SKIP_DIRS:
                        continue
                    child = directory / entry.name
                    if part == "**":
                        if entry.is_dir(follow_symlinks=False):
                            yield from walk(child, index)
                        elif index == len(parts) - 1 and entry.is_file():
                            yield from walk(child, index + 1)
                    elif fnmatch(entry.name, part) and (
                        index + 1 == len(parts) or entry.is_dir()
                    ):
                        yield from walk(child, index + 1)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            return

    matches = walk(root, 0)
    if parts.count("**") < 2 and ".." not in parts:
        yield from matches
        return

    seen_paths: set[str] = set()
    for path in matches:
        spelling = path.as_posix()
        if spelling not in seen_paths:
            seen_paths.add(spelling)
            yield path


def _find(root: Path, pattern: str, cancelled: Event, work_dir: Path) -> Result:
    if not root.is_dir():
        return Result("搜索目录不存在或不可访问", is_error=True)
    try:
        paths = nsmallest(
            MAX_MATCHES + 1,
            (
                path.relative_to(root).as_posix()
                for path in matching_files(
                    root, pattern, cancelled, project_root=work_dir
                )
            ),
        )
    except (ValueError, NotImplementedError):
        return Result("无效的文件匹配模式", is_error=True)
    if not paths:
        return Result("无匹配")
    text = "\n".join(paths[:MAX_MATCHES])
    return Result(text + TRUNCATION if len(paths) > MAX_MATCHES else text)
