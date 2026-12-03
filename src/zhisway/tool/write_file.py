import asyncio
import os
import stat
from collections.abc import Callable
from contextlib import nullcontext, suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from . import Result, parse_arguments
from .file_history import ACTIVE_HISTORY, HistoryError
from .file_state_cache import (
    FileStateCache,
    FileStateError,
    FileVersion,
    require_unchanged,
)


class WriteFileTool:
    category = "write"

    def __init__(
        self, work_dir: Path, *, file_state_cache: FileStateCache | None = None
    ) -> None:
        self._work_dir = work_dir
        self._file_state_cache = file_state_cache

    def name(self) -> str:
        return "write_file"

    def description(self) -> str:
        return "创建或完全覆盖 UTF-8 文本文件。覆盖前先用 read_file 读取已有文件。"

    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        }

    async def execute(self, args: str) -> Result:
        values = parse_arguments(args)
        path = await asyncio.to_thread(_resolve_target, self._work_dir / values["path"])
        data = values["content"].encode("utf-8")
        cache = self._file_state_cache
        lock = cache.write_lock if cache is not None else nullcontext()
        try:
            async with lock:
                check_current = None
                if cache is not None:
                    expected = await cache.require_read(path, allow_create=True)

                    def check_current() -> None:
                        require_unchanged(path, expected)

                version = await _write_bytes(path, data, check_current=check_current)
                if cache is not None:
                    cache.record(path, version)
        except FileStateError as error:
            return Result(str(error), is_error=True)
        return Result(f"已写入 {values['path']}（{len(data)} 字节）")


def _resolve_target(path: Path) -> Path:
    return path.resolve(strict=path.is_symlink())


async def _write_bytes(
    target: Path,
    data: bytes,
    *,
    check_current: Callable[[], None] | None = None,
) -> FileVersion:
    gate = Lock()
    cancelled = False
    replacing = False

    def write() -> FileVersion | None:
        nonlocal replacing
        temporary: Path | None = None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(
                dir=target.parent, prefix=".zhisway-", delete=False
            ) as file:
                temporary = Path(file.name)
                file.write(data)
            if os.name != "nt":
                with suppress(FileNotFoundError):
                    os.chmod(temporary, stat.S_IMODE(target.stat().st_mode))
            version = FileVersion.from_stat(temporary.stat())

            def replace() -> FileVersion | None:
                nonlocal replacing
                if check_current is not None:
                    check_current()
                with gate:
                    if cancelled:
                        return None
                    replacing = True
                os.replace(temporary, target)
                return version

            history = ACTIVE_HISTORY.get()
            if history is not None:
                try:
                    return history.track_write(target, data, replace)
                except HistoryError as error:
                    raise FileStateError(str(error)) from error
            return replace()
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    worker = asyncio.create_task(asyncio.to_thread(write))
    try:
        version = await asyncio.shield(worker)
    except asyncio.CancelledError:
        with gate:
            cancelled = not replacing
        version = await asyncio.shield(worker)
        if cancelled:
            raise
    assert version is not None
    return version
