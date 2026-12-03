import asyncio
import stat
from dataclasses import dataclass
from os import stat_result
from pathlib import Path


class FileStateError(OSError):
    pass


@dataclass(frozen=True)
class FileVersion:
    device: int
    inode: int
    size: int
    modified_ns: int

    @classmethod
    def from_stat(cls, info: stat_result) -> "FileVersion":
        return cls(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _current_version(path: Path) -> FileVersion | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise FileStateError("目标不是常规文件")
    return FileVersion.from_stat(info)


def require_unchanged(path: Path, expected: FileVersion | None) -> None:
    if _current_version(path) != expected:
        raise FileStateError("文件在写入前发生变化，请重新读取后再修改")


class FileStateCache:
    def __init__(self) -> None:
        self.write_lock = asyncio.Lock()
        self._versions: dict[Path, FileVersion] = {}

    def record(self, path: Path, version: FileVersion) -> None:
        self._versions[path] = version

    def invalidate(self) -> None:
        self._versions.clear()

    async def require_read(
        self, path: Path, *, allow_create: bool = False
    ) -> FileVersion | None:
        current = await asyncio.to_thread(_current_version, path)
        if current is None:
            if allow_create:
                return None
            raise FileStateError("找不到可编辑的文件")
        observed = self._versions.get(path)
        if observed is None:
            raise FileStateError("请先用 read_file 读取已有文件")
        if current != observed:
            raise FileStateError("文件在上次读取后发生变化，请重新读取后再修改")
        return current
