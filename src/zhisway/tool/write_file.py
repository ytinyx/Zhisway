import asyncio
import os
import stat
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from . import Result, parse_arguments


class WriteFileTool:
    category = "write"

    def __init__(self, work_dir: Path) -> None:
        self._work_dir = work_dir

    def name(self) -> str:
        return "write_file"

    def description(self) -> str:
        return "创建或完全覆盖 UTF-8 文本文件，按需创建父目录。"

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
        await _write_bytes(path, data)
        return Result(f"已写入 {values['path']}（{len(data)} 字节）")


def _resolve_target(path: Path) -> Path:
    return path.resolve(strict=path.is_symlink())


async def _write_bytes(
    target: Path,
    data: bytes,
    *,
    check_current: Callable[[], None] | None = None,
) -> None:
    gate = Lock()
    cancelled = False
    replacing = False

    def write() -> None:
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
            if check_current is not None:
                check_current()
            with gate:
                if cancelled:
                    return
                replacing = True
            os.replace(temporary, target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    worker = asyncio.create_task(asyncio.to_thread(write))
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        with gate:
            cancelled = not replacing
        await asyncio.shield(worker)
        if cancelled:
            raise
