from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from threading import RLock
from uuid import uuid4

from .const import (
    ESTIMATE_CHARS_PER_TOKEN,
    MAX_AUTO_FAILURES,
    MAX_FILE_TOKENS,
    MAX_RECOVERY_FILES,
)

MAX_FILE_BYTES = int(MAX_FILE_TOKENS * ESTIMATE_CHARS_PER_TOKEN)
FILE_TRUNCATION = "\n(content truncated)"


SESSION_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{4}")


def session_path(work_dir: Path, *parts: str) -> Path:
    """Resolve managed paths without following redirects inside the sessions tree."""
    root = work_dir.resolve()
    path = root / ".zhisway" / "sessions"
    target = path.joinpath(*parts)
    if target.is_relative_to(path):
        resolved = target.resolve()
        # On Windows, concurrent parent creation may change PATH_NOT_FOUND to
        # FILE_NOT_FOUND during realpath and leave the extended prefix attached.
        if resolved != target and str(resolved).startswith("\\\\?\\"):
            resolved = target.resolve()
        if resolved == target:
            return target
    raise PermissionError("会话路径重定向或位于会话目录外")


@dataclass(frozen=True)
class SessionContext:
    work_dir: Path
    session_id: str
    fork_id: str = ""
    checkout_root: Path | None = None
    checkout_id: str = ""

    @property
    def operation_root(self) -> Path:
        return self.checkout_root or self.work_dir

    def in_checkout(self, root: Path, checkout_id: str) -> SessionContext:
        if re.fullmatch(r"[0-9a-f]{32}", checkout_id) is None:
            raise ValueError("工作树标识无效。")
        return replace(self, checkout_root=root.resolve(), checkout_id=checkout_id)

    def in_original(self) -> SessionContext:
        return replace(self, checkout_root=None, checkout_id="")

    @property
    def session_dir(self) -> Path:
        return session_path(self.work_dir, *self._directories())

    @property
    def spill_dir(self) -> Path:
        return session_path(self.work_dir, *self._directories(), "tool-results")

    def _directories(self) -> tuple[str, ...]:
        return (self.session_id, self.fork_id) if self.fork_id else (self.session_id,)

    def fork(self) -> SessionContext:
        return replace(self, fork_id=f".fork-{uuid4().hex}")

    @classmethod
    def create(cls, work_dir: Path) -> SessionContext:
        work_dir = work_dir.resolve()
        while True:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            session = cls(work_dir, f"{stamp}-{uuid4().hex[:4]}")
            try:
                session.session_dir.mkdir(parents=True, exist_ok=False)
            except FileExistsError:
                if session.session_dir.exists():
                    continue
                return session
            except (OSError, RuntimeError):
                return session  # A read-only workspace can still send model requests.
            try:
                session.ensure_spill_dir()
            except (OSError, RuntimeError):
                pass
            return session

    @classmethod
    def open(cls, work_dir: Path, session_id: str) -> SessionContext:
        if SESSION_ID.fullmatch(session_id) is None:
            raise ValueError("会话 ID 格式无效")
        datetime.strptime(session_id[:15], "%Y%m%d-%H%M%S")
        session = cls(work_dir.resolve(), session_id)
        if not session.session_dir.is_dir():
            raise FileNotFoundError("会话目录不存在")
        return session

    def ensure_spill_dir(self) -> Path:
        folder = self.spill_dir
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
