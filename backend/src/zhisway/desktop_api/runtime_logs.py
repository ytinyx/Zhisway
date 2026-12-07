"""Read the public diagnostics from a workspace's model call logs."""

import json
import os
import re
import stat
from collections.abc import Iterator
from datetime import UTC, datetime
from errno import ELOOP
from hashlib import sha256
from heapq import heappush, heappushpop, nlargest
from pathlib import Path
from typing import TypedDict

from ..llm.call_log import mask_credentials

_FILE_NAME = re.compile(r"model-calls-[0-9a-f]{32}\.jsonl")
_MAX_ENTRIES = 150
_MAX_FILES = 16
_MAX_FILE_BYTES = 256 * 1024
_MAX_TEXT = 512
_MAX_NUMBER = 2**53 - 1


class RuntimeLogEntry(TypedDict):
    id: str
    time: str | None
    provider: str | None
    model: str | None
    protocol: str | None
    purpose: str | None
    status: str | None
    latency_ms: int | None
    first_text_ms: int | None
    prompt_tokens: int | None
    completion_tokens: int | None
    error_type: str | None
    error_stage: str | None
    tool_names: list[str]


class RuntimeLogs(TypedDict):
    entries: list[RuntimeLogEntry]
    limited: bool


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _directory_chain(root: Path) -> list[os.stat_result]:
    config = root / ".zhisway"
    folder = config / "logs"
    chain = []
    for path in (root, config, folder):
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return []
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            return []
        chain.append(info)
    try:
        return chain if folder.resolve(strict=True) == folder else []
    except (FileNotFoundError, NotADirectoryError, RuntimeError):
        return []


def _is_log_file(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not _is_link(info)


def _matching_files(folder: Path) -> Iterator[tuple[int, str, os.stat_result]]:
    with os.scandir(folder) as entries:
        for entry in entries:
            if not _FILE_NAME.fullmatch(entry.name):
                continue
            try:
                # DirEntry.stat omits file identity and hard link count on Windows.
                info = Path(entry.path).lstat()
            except FileNotFoundError:
                continue
            if _is_log_file(info) and info.st_size > 0:
                yield info.st_mtime_ns, entry.name, info


def _open_readonly(path: str, flags: int) -> int:
    return os.open(
        path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    )


def _read_tail(path: Path, selected: os.stat_result) -> tuple[bytes, int, bool] | None:
    try:
        before = path.lstat()
        if not _is_log_file(before) or not os.path.samestat(selected, before):
            return None
        with open(path, "rb", opener=_open_readonly) as stream:
            opened = os.fstat(stream.fileno())
            if not _is_log_file(opened) or not os.path.samestat(before, opened):
                return None
            offset = max(0, opened.st_size - _MAX_FILE_BYTES)
            stream.seek(max(0, offset - 1))
            starts_on_line = offset == 0 or stream.read(1) == b"\n"
            data = stream.read(min(opened.st_size, _MAX_FILE_BYTES))
            current = path.lstat()
            if not _is_log_file(current) or not os.path.samestat(opened, current):
                return None
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as error:
        if error.errno == ELOOP:
            return None
        raise

    if not starts_on_line:
        end = data.find(b"\n")
        if end < 0:
            return b"", offset, True
        return data[end + 1 :], offset + end + 1, True
    return data, offset, offset > 0


def _rows(data: bytes, offset: int) -> Iterator[tuple[int, dict]]:
    start = 0
    while (end := data.find(b"\n", start)) >= 0:
        position = offset + start
        line = data[start:end]
        start = end + 1
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict):
            yield position, row


def _text(value: object, secrets: tuple[str, ...]) -> str | None:
    if isinstance(value, str) and len(value) <= _MAX_TEXT and value.isprintable():
        return mask_credentials(value, secrets)
    return None


def _number(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= _MAX_NUMBER else None


def _time(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > _MAX_TEXT:
        return None
    try:
        time = datetime.fromisoformat(value)
        return time.astimezone(UTC) if time.tzinfo else time.replace(tzinfo=UTC)
    except (ValueError, OverflowError):
        return None


def _entry(
    row: dict, entry_id: str, timestamp: datetime | None, secrets: tuple[str, ...]
) -> RuntimeLogEntry:
    usage = row.get("tokens")
    if not isinstance(usage, dict):
        usage = {}
    tools = row.get("tool_calls")
    names = []
    if isinstance(tools, list):
        for tool in tools:
            # Older logs stored tool names directly in this array.
            value = tool.get("name") if isinstance(tool, dict) else tool
            if name := _text(value, secrets):
                names.append(name)
    return {
        "id": entry_id,
        "time": _text(row.get("time"), secrets) if timestamp is not None else None,
        "provider": _text(row.get("provider"), secrets),
        "model": _text(row.get("model"), secrets),
        "protocol": _text(row.get("protocol"), secrets),
        "purpose": _text(row.get("purpose"), secrets),
        "status": _text(row.get("status"), secrets),
        "latency_ms": _number(row.get("latency_ms")),
        "first_text_ms": _number(row.get("first_text_ms")),
        "prompt_tokens": _number(usage.get("prompt_tokens")),
        "completion_tokens": _number(usage.get("completion_tokens")),
        "error_type": _text(row.get("error_type"), secrets),
        "error_stage": _text(row.get("error_stage"), secrets),
        "tool_names": names,
    }


def read_runtime_logs(root: Path, secrets: tuple[str, ...]) -> RuntimeLogs:
    folder = root / ".zhisway" / "logs"
    directories = _directory_chain(root)
    if not directories:
        return {"entries": [], "limited": False}
    try:
        files = nlargest(_MAX_FILES + 1, _matching_files(folder))
    except (FileNotFoundError, NotADirectoryError):
        return {"entries": [], "limited": False}
    limited = len(files) > _MAX_FILES
    oldest = datetime.min.replace(tzinfo=UTC)
    entries: list[tuple[tuple[datetime, int, str, int], RuntimeLogEntry]] = []
    for modified, name, selected in files[:_MAX_FILES]:
        tail = _read_tail(folder / name, selected)
        if tail is None:
            continue
        data, offset, skipped = tail
        limited |= skipped
        for position, row in _rows(data, offset):
            timestamp = _time(row.get("time"))
            entry_id = sha256(f"{name}:{position}".encode()).hexdigest()[:24]
            entry = _entry(row, entry_id, timestamp, secrets)
            if not any(
                value is not None and value != []
                for field, value in entry.items()
                if field != "id"
            ):
                continue
            candidate = ((timestamp or oldest, modified, name, position), entry)
            if len(entries) < _MAX_ENTRIES:
                heappush(entries, candidate)
            else:
                heappushpop(entries, candidate)
                limited = True

    current = _directory_chain(root)
    if not current or not all(
        os.path.samestat(original, latest)
        for original, latest in zip(directories, current)
    ):
        return {"entries": [], "limited": False}
    return {
        "entries": [entry for _, entry in sorted(entries, reverse=True)],
        "limited": limited,
    }
