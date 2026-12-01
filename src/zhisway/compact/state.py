from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from threading import RLock
from time import time
from uuid import uuid4

from .const import (
    ESTIMATE_CHARS_PER_TOKEN,
    MAX_AUTO_FAILURES,
    MAX_FILE_TOKENS,
    MAX_RECOVERY_FILES,
)

MAX_FILE_BYTES = int(MAX_FILE_TOKENS * ESTIMATE_CHARS_PER_TOKEN)
FILE_TRUNCATION = "\n(content truncated)"


@dataclass(frozen=True)
class SessionContext:
    work_dir: Path
    session_id: str

    @property
    def spill_dir(self) -> Path:
        return (
            self.work_dir / ".zhisway" / "sessions" / self.session_id / "tool-results"
        )

    @classmethod
    def create(cls, work_dir: Path) -> SessionContext:
        session = cls(work_dir.resolve(), f"{int(time())}-{uuid4().hex[:12]}")
        try:
            session.ensure_spill_dir()
        except (OSError, RuntimeError):
            # A read-only project can still send ordinary model requests.
            pass
        return session

    def ensure_spill_dir(self) -> Path:
        folder = self.spill_dir.resolve()
        if not folder.is_relative_to(self.work_dir):
            raise PermissionError("工具结果目录在工作区外")
        folder.mkdir(parents=True, exist_ok=True)
        return folder


@dataclass
class ContentReplacementState:
    seen_ids: set[str] = field(default_factory=set)
    replacements: dict[str, str] = field(default_factory=dict)
    lock: RLock = field(default_factory=RLock, repr=False)


@dataclass(frozen=True)
class FileReadRecord:
    path: str
    content: str
    timestamp: str
    start_line: int = 1


class RecoveryState:
    def __init__(self) -> None:
        self._lock = RLock()
        self._records: dict[str, FileReadRecord] = {}

    def record_file(self, path: str, content: str, *, start_line: int = 1) -> None:
        encoded = content.encode("utf-8")
        if len(encoded) > MAX_FILE_BYTES:
            limit = MAX_FILE_BYTES - len(FILE_TRUNCATION)
            content = encoded[:limit].decode("utf-8", errors="ignore") + FILE_TRUNCATION
        with self._lock:
            if path in self._records:
                self._records.pop(path)
            elif len(self._records) >= MAX_RECOVERY_FILES:
                self._records.pop(next(iter(self._records)))
            self._records[path] = FileReadRecord(
                path,
                content,
                datetime.now().astimezone().isoformat(timespec="seconds"),
                start_line=start_line,
            )

    def snapshot(self) -> list[FileReadRecord]:
        with self._lock:
            return list(reversed(self._records.values()))


class AutoCompactTrackingState:
    def __init__(self) -> None:
        self._lock = RLock()
        self._failures = 0

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0

    def tripped(self) -> bool:
        with self._lock:
            return self._failures >= MAX_AUTO_FAILURES
