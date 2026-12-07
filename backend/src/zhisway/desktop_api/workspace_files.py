import os
import stat
from collections.abc import Iterator
from heapq import nsmallest
from pathlib import Path

MAX_ENTRIES = 500
_PRIVATE_NAMES = {".git", ".zhisway", ".zhisway.yaml"}


class InvalidFileDirectory(ValueError):
    """The requested directory is not a browsable workspace path."""


def _supported_name(name: str) -> bool:
    if (
        not name
        or name in {".", ".."}
        or name.casefold() in _PRIVATE_NAMES
        or any(char in name for char in ("\\", ":", "\0"))
        or (os.name == "nt" and name.rstrip(" .") != name)
    ):
        return False
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _require_directory(path: Path) -> None:
    info = path.lstat()
    if _is_link(info):
        raise InvalidFileDirectory
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError


def _visible_entries(
    entries: Iterator[os.DirEntry[str]], directory: str, secrets: tuple[str, ...]
) -> Iterator[dict]:
    for entry in entries:
        name = entry.name
        if not _supported_name(name):
            continue
        relative = f"{directory}/{name}" if directory else name
        if any(secret in relative for secret in secrets):
            continue
        try:
            info = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        if _is_link(info):
            continue
        is_directory = stat.S_ISDIR(info.st_mode)
        if is_directory or stat.S_ISREG(info.st_mode):
            yield {"name": name, "path": relative, "directory": is_directory}


def list_workspace_files(root: Path, directory: str, secrets: tuple[str, ...]) -> dict:
    parts = directory.split("/") if directory else []
    secrets = tuple(secret for secret in secrets if secret)
    if any(not _supported_name(part) for part in parts) or any(
        secret in directory for secret in secrets
    ):
        raise InvalidFileDirectory

    path = root
    _require_directory(path)
    for part in parts:
        path /= part
        _require_directory(path)
    if path.resolve(strict=True) != path:
        raise InvalidFileDirectory

    with os.scandir(path) as scan:
        entries = nsmallest(
            MAX_ENTRIES + 1,
            _visible_entries(scan, directory, secrets),
            key=lambda item: (
                not item["directory"],
                item["name"].casefold(),
                item["name"],
            ),
        )
    return {"entries": entries[:MAX_ENTRIES], "truncated": len(entries) > MAX_ENTRIES}
