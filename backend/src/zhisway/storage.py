import errno
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO


class FileLock:
    def __init__(self, file: BinaryIO) -> None:
        self._file = file

    def close(self) -> None:
        """Release the lock by closing its file handle."""
        self._file.close()


def try_file_lock(path: Path) -> FileLock | None:
    """Open a lock file and return None if another handle owns its lock."""
    file = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        file.close()
        if error.errno in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
            return None
        raise
    return FileLock(file)


def atomic_write_text(path: Path, content: str) -> None:
    """Replace a text file with a complete UTF-8 write in the same directory."""
    temporary = None
    try:
        with NamedTemporaryFile(
            dir=path.parent, mode="w", encoding="utf-8", newline="\n", delete=False
        ) as file:
            temporary = Path(file.name)
            file.write(content)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
