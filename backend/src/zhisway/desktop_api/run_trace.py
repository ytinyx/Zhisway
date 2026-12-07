"""Store diagnostics for desktop runs without storing conversation content."""

import os
import re
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from time import monotonic_ns
from weakref import WeakValueDictionary

from ..llm.call_log import diagnostic_path, mask_credentials
from .runtime_logs import _is_link, _is_log_file

_DB_NAME = "run-traces.sqlite3"
_PAGE_SIZE = 40
_MAX_TEXT = 512
_MAX_NUMBER = 2**53 - 1
_STEP_ID = re.compile(r"[a-zA-Z0-9_:.-]{1,128}")
_WORKSPACE_LOCKS = WeakValueDictionary()
_WORKSPACE_LOCKS_GUARD = Lock()
_SCHEMA = """
CREATE TABLE IF NOT EXISTS trace_runs (
    run_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    operation TEXT NOT NULL,
    model TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    duration_ms INTEGER,
    error TEXT
);
CREATE INDEX IF NOT EXISTS trace_runs_recent
    ON trace_runs(started_at DESC, run_id DESC);
CREATE INDEX IF NOT EXISTS trace_runs_session_recent
    ON trace_runs(session_id, started_at DESC, run_id DESC);
CREATE TABLE IF NOT EXISTS trace_steps (
    sequence INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES trace_runs(run_id),
    id TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    purpose TEXT,
    target TEXT,
    continuation INTEGER NOT NULL,
    offset_ms INTEGER NOT NULL,
    duration_ms INTEGER,
    status TEXT NOT NULL DEFAULT 'running',
    error TEXT,
    error_stage TEXT,
    UNIQUE(run_id, id)
);
CREATE INDEX IF NOT EXISTS trace_steps_in_order ON trace_steps(run_id, sequence);
"""
_RUN_COLUMNS = (
    "run_id, session_id, started_at, operation, model, status, duration_ms, error"
)
_STEP_COLUMNS = (
    "id, kind, name, purpose, target, continuation, offset_ms, duration_ms, "
    "status, error, error_stage"
)


def _directory(path: Path, *, create: bool) -> os.stat_result:
    if create:
        try:
            path.mkdir()
        except FileExistsError:
            pass
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or _is_link(info):
        raise PermissionError("Unsafe trace directory")
    return info


def _file(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not _is_log_file(info):
        raise PermissionError("Unsafe trace database file")
    return info


@contextmanager
def _database(
    root: Path, *, write: bool = False, create: bool = False
) -> Iterator[sqlite3.Connection | None]:
    config = root / ".zhisway"
    folder = config / "logs"
    path = folder / _DB_NAME
    try:
        original_root = _directory(root, create=False)
        if root.resolve(strict=True) != root:
            raise PermissionError("Unsafe trace root")
        original_config = _directory(config, create=create)
        original_folder = _directory(folder, create=create)
    except FileNotFoundError:
        yield None
        return
    directories = (
        (root, original_root),
        (config, original_config),
        (folder, original_folder),
    )

    def verify_directories() -> None:
        if folder.resolve(strict=True) != folder or any(
            not os.path.samestat(original, _directory(directory, create=False))
            for directory, original in directories
        ):
            raise PermissionError("Trace directory changed")

    def verify_sidecars() -> None:
        for suffix in ("-journal", "-wal", "-shm"):
            _file(path.with_name(path.name + suffix))

    verify_directories()
    before = _file(path)
    verify_sidecars()
    if before is None and create:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        verify_directories()
        before = _file(path)
    if before is None or (not write and not before.st_size):
        yield None
        return
    mode = "rw" if write else "ro"
    with closing(
        sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=0.25)
    ) as db:
        verify_directories()
        current = _file(path)
        if current is None or not os.path.samestat(before, current):
            raise PermissionError("Trace database changed")
        verify_sidecars()
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            yield db
            verify_directories()
            current = _file(path)
            if current is None or not os.path.samestat(before, current):
                raise PermissionError("Trace database changed")
            verify_sidecars()


def _text(value: str | None, secrets: tuple[str, ...]) -> str | None:
    if not isinstance(value, str) or len(value) > _MAX_TEXT or not value.isprintable():
        return None
    return mask_credentials(value, secrets)[:_MAX_TEXT]


def _time_ms(value: int | None, now: int, start: int) -> int:
    elapsed = (now - start) // 1_000_000 if value is None else value
    return min(_MAX_NUMBER, max(0, elapsed))


def _target(value: str | None, secrets: tuple[str, ...]) -> str | None:
    return diagnostic_path(value, secrets) if isinstance(value, str) and value else None


def _write_lock(root: Path):
    # SQLite allows one writer. Serialize local writers so a busy workspace
    # doesn't make one of its own runs lose updates to the short lock timeout.
    with _WORKSPACE_LOCKS_GUARD:
        lock = _WORKSPACE_LOCKS.get(root)
        if lock is None:
            lock = Lock()
            _WORKSPACE_LOCKS[root] = lock
        return lock


class RunTrace:
    """Write one run's metadata with independent transactions for each update."""

    def __init__(
        self,
        root: Path,
        *,
        run_id: str,
        session_id: str,
        model: str,
        operation: str,
        secrets: tuple[str, ...] = (),
    ) -> None:
        self._root = root
        self._run_id = run_id
        self._session_id = session_id
        self._model = _text(model, secrets)
        self._operation = _text(operation, ()) or "chat"
        self._secrets = secrets
        self._started: int | None = None
        self._step_starts: dict[str, int] = {}
        self._lock = _write_lock(root)
        self._recorded = False
        self._finished = False

    def start(self) -> None:
        with self._lock:
            if self._started is not None:
                return
            self._started = monotonic_ns()
            started_at = datetime.now(UTC).isoformat(timespec="microseconds")
            try:
                with _database(self._root, write=True, create=True) as db:
                    if db is None:
                        return
                    db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA)
                    insert = db.execute(
                        "INSERT INTO trace_runs (run_id, session_id, started_at, operation, model) "
                        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(run_id) DO NOTHING",
                        (
                            self._run_id,
                            self._session_id,
                            started_at,
                            self._operation,
                            self._model,
                        ),
                    )
            except (OSError, sqlite3.Error, RuntimeError):
                # Diagnostics are best effort. A failing store must not stop a turn.
                return
            self._recorded = insert.rowcount == 1

    def begin_step(
        self,
        step_id: str,
        *,
        kind: str,
        name: str,
        purpose: str | None = None,
        target: str | None = None,
        continuation: bool = False,
    ) -> None:
        with self._lock:
            if (
                self._started is None
                or not self._recorded
                or self._finished
                or step_id in self._step_starts
                or not _STEP_ID.fullmatch(step_id)
            ):
                return
            now = monotonic_ns()
            try:
                with _database(self._root, write=True) as db:
                    if db is not None:
                        db.execute(
                            "INSERT INTO trace_steps "
                            "(run_id, id, kind, name, purpose, target, continuation, offset_ms) "
                            "SELECT run_id, ?, ?, ?, ?, ?, ?, ? FROM trace_runs "
                            "WHERE run_id = ? AND status = 'running' "
                            "ON CONFLICT(run_id, id) DO NOTHING",
                            (
                                step_id,
                                kind,
                                _text(name, self._secrets) or kind,
                                _text(purpose, self._secrets),
                                _target(target, self._secrets),
                                int(continuation),
                                _time_ms(None, now, self._started),
                                self._run_id,
                            ),
                        )
            except (OSError, sqlite3.Error, RuntimeError):
                return
            self._step_starts[step_id] = now

    def end_step(
        self,
        step_id: str,
        *,
        status: str,
        duration_ms: int | None = None,
        error: str | None = None,
        error_stage: str | None = None,
    ) -> None:
        with self._lock:
            started = self._step_starts.pop(step_id, None)
            if started is None or self._finished:
                return
            duration = _time_ms(duration_ms, monotonic_ns(), started)
            try:
                with _database(self._root, write=True) as db:
                    if db is not None:
                        db.execute(
                            "UPDATE trace_steps SET status = ?, duration_ms = ?, error = ?, error_stage = ? "
                            "WHERE run_id = ? AND id = ? AND status = 'running'",
                            (
                                status,
                                duration,
                                _text(error, self._secrets),
                                _text(error_stage, self._secrets),
                                self._run_id,
                                step_id,
                            ),
                        )
            except (OSError, sqlite3.Error, RuntimeError):
                pass

    def finish(
        self, outcome: str, *, duration_ms: int | None = None, error: str | None = None
    ) -> None:
        with self._lock:
            if self._started is None or not self._recorded or self._finished:
                return
            self._finished = True
            self._step_starts.clear()
            duration = _time_ms(duration_ms, monotonic_ns(), self._started)
            try:
                with _database(self._root, write=True) as db:
                    if db is not None:
                        db.execute(
                            "UPDATE trace_runs SET status = ?, duration_ms = ?, error = ? "
                            "WHERE run_id = ? AND status = 'running'",
                            (
                                outcome,
                                duration,
                                _text(error, self._secrets),
                                self._run_id,
                            ),
                        )
                        db.execute(
                            "UPDATE trace_steps SET status = ? "
                            "WHERE run_id = ? AND status = 'running'",
                            (
                                "cancelled"
                                if outcome == "cancelled"
                                else "interrupted",
                                self._run_id,
                            ),
                        )
            except (OSError, sqlite3.Error, RuntimeError):
                pass


def _public(
    row: sqlite3.Row, secrets: tuple[str, ...], text_fields: tuple[str, ...]
) -> dict:
    result = dict(row)
    for field in text_fields:
        result[field] = _text(result[field], secrets)
    return result


def _summary(
    row: sqlite3.Row, active_runs: frozenset[str], secrets: tuple[str, ...]
) -> dict:
    result = _public(row, secrets, ("model", "error"))
    if result["status"] == "running" and result["run_id"] not in active_runs:
        result["status"] = "interrupted"
    return result


def read_run_traces(
    root: Path,
    *,
    session_id: str | None,
    offset: int,
    active_runs: frozenset[str],
    secrets: tuple[str, ...],
) -> dict:
    with _database(root) as db:
        if db is None:
            return {"runs": [], "has_more": False}
        scope, params = (
            ("WHERE session_id = ?", (session_id,)) if session_id else ("", ())
        )
        rows = db.execute(
            f"SELECT {_RUN_COLUMNS} FROM trace_runs {scope} "
            "ORDER BY started_at DESC, run_id DESC LIMIT ? OFFSET ?",
            (*params, _PAGE_SIZE + 1, offset),
        ).fetchall()
        return {
            "runs": [_summary(row, active_runs, secrets) for row in rows[:_PAGE_SIZE]],
            "has_more": len(rows) > _PAGE_SIZE,
        }


def read_run_trace(
    root: Path, run_id: str, *, active_runs: frozenset[str], secrets: tuple[str, ...]
) -> dict | None:
    with _database(root) as db:
        if db is None:
            return None
        db.execute("BEGIN")
        row = db.execute(
            f"SELECT {_RUN_COLUMNS} FROM trace_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is None:
            return None
        summary = _summary(row, active_runs, secrets)
        steps = []
        rows = db.execute(
            f"SELECT {_STEP_COLUMNS} FROM trace_steps WHERE run_id = ? ORDER BY sequence",
            (run_id,),
        )
        for row in rows:
            step = _public(row, secrets, ("name", "purpose", "error", "error_stage"))
            step["name"] = step["name"] or step["kind"]
            step["target"] = _target(step["target"], secrets)
            step["continuation"] = bool(step["continuation"])
            if step["status"] == "running" and summary["status"] != "running":
                step["status"] = "interrupted"
            steps.append(step)
        return {**summary, "steps": steps}
