from __future__ import annotations

import asyncio
import json
import os
import stat
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Lock
from time import time
from typing import BinaryIO, Literal

from ..compact.state import SESSION_ID, SessionContext, session_path
from ..compact.summary_prompt import SummaryMessage
from ..llm import Message, Usage, mask_credentials
from ..storage import FileLock, try_file_lock
from .usage_metrics import TurnUsageMetrics

RecordKind = Literal[
    "message",
    "turn_end",
    "rollback",
    "compact",
    "resume_boundary",
    "session_seed",
    "memory_processed",
    "usage",
    "usage_metrics",
    "checkpoint",
    "rewind",
]
Origin = Literal["user", "command", "team"]
Outcome = Literal[
    "success", "cancelled", "truncated", "empty", "limit", "error", "handed_off"
]
OUTCOMES = {
    "success",
    "cancelled",
    "truncated",
    "empty",
    "limit",
    "error",
    "handed_off",
}


@dataclass(frozen=True)
class Record:
    kind: RecordKind
    message: Message | None = None
    turn_id: str | None = None
    origin: Origin = "user"
    outcome: Outcome | None = None
    model: str | None = None
    messages: tuple[Message, ...] = ()
    discard_range: tuple[int, int] | None = None
    processed_turn_ids: tuple[str, ...] = ()
    ts: int = field(default_factory=lambda: int(time()))
    usage: Usage | None = None
    usage_incomplete: bool = False
    checkpoint_id: str = ""
    file_head: str = ""
    label: str = ""
    rewind_mode: str = ""
    transaction_id: str = ""
    usage_metrics: TurnUsageMetrics | None = None


def _mask_arguments(raw: str, secrets: tuple[str, ...]) -> str:
    """Keep the provider's JSON string verbatim unless one of its values needs masking."""
    if not secrets:
        return raw

    def redact(value):
        if isinstance(value, str):
            return mask_credentials(value, secrets)
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, dict):
            return {redact(key): redact(item) for key, item in value.items()}
        return value

    try:
        parsed = json.loads(raw)
        safe = redact(parsed)
        if safe != parsed:
            return json.dumps(safe, ensure_ascii=False)
    except (ValueError, RecursionError):
        pass
    return mask_credentials(raw, secrets)


def _encode_message(message: Message, secrets: tuple[str, ...]) -> dict:
    def mask(text: str) -> str:
        return mask_credentials(text, secrets)

    data = {"role": message.role, "content": mask(message.content)}
    replay = message.reasoning_replay
    if (
        message.role == "assistant"
        and replay is not None
        and (not replay.blocks or data["content"] == message.content)
        and all(mask(value) == value for value in replay.content_values())
    ):
        data["reasoning_replay"] = asdict(replay)
    if message.tool_calls:
        data["tool_calls"] = [
            {
                "id": mask(c.id),
                "name": mask(c.name),
                "input": _mask_arguments(c.input, secrets),
            }
            for c in message.tool_calls
        ]
    if message.tool_results:
        data["tool_results"] = [
            {
                "tool_call_id": mask(r.tool_call_id),
                "content": mask(r.content),
                "is_error": r.is_error,
            }
            for r in message.tool_results
        ]
    if isinstance(message, SummaryMessage):
        end = message.summary_end
        data.update(
            message_type="summary",
            omitted_user_messages=[
                mask(text) for text in message.omitted_user_messages
            ],
            has_bridge=message.has_bridge,
            summary_end=None if end is None else len(mask(message.content[:end])),
        )
    return data


def _encode(record: Record, secrets: tuple[str, ...]) -> bytes:
    data = {"v": 1, "type": record.kind, "ts": record.ts}
    if record.turn_id is not None:
        data["turn_id"] = mask_credentials(record.turn_id, secrets)
    if record.outcome is not None:
        data["outcome"] = record.outcome
    if record.kind == "message":
        if record.message is None:
            raise ValueError("消息记录缺少消息")
        data.update(_encode_message(record.message, secrets), origin=record.origin)
        if record.model is not None:
            data["model"] = mask_credentials(record.model, secrets)
    elif record.kind in {"compact", "resume_boundary", "session_seed"}:
        data["messages"] = [_encode_message(m, secrets) for m in record.messages]
        if record.kind == "session_seed":
            data["label"] = mask_credentials(record.label, secrets)
            if record.model is not None:
                data["model"] = mask_credentials(record.model, secrets)
        if record.discard_range is not None:
            data["discard_range"] = record.discard_range
    elif record.kind == "memory_processed":
        data["processed_turn_ids"] = [
            mask_credentials(t, secrets) for t in record.processed_turn_ids
        ]
    elif record.kind == "usage":
        if record.usage is None:
            raise ValueError("用量记录缺少 Token 增量")
        data.update(
            input_tokens=record.usage.input_tokens,
            output_tokens=record.usage.output_tokens,
            incomplete=record.usage_incomplete,
        )
    elif record.kind == "usage_metrics":
        if record.usage_metrics is None:
            raise ValueError("缺少会话统计")
        metrics = asdict(record.usage_metrics)
        metrics["turn_id"] = mask_credentials(metrics["turn_id"], secrets)
        if metrics["last_call"] is not None:
            call = metrics["last_call"]
            call["model"] = mask_credentials(call["model"], secrets)
        data["metrics"] = metrics
    elif record.kind == "checkpoint":
        data.update(
            checkpoint=record.checkpoint_id,
            file_head=record.file_head,
            label=mask_credentials(record.label, secrets)[:72],
        )
    elif record.kind == "rewind":
        data.update(
            checkpoint=record.checkpoint_id,
            mode=record.rewind_mode,
            transaction=record.transaction_id,
        )
    return (json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n").encode(
        "utf-8"
    )


def managed_file(session: SessionContext, *parts: str) -> Path:
    path = session_path(session.work_dir, *parts)
    try:
        info = path.stat()
    except FileNotFoundError:
        return path
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise PermissionError("会话文件需要为独立普通文件")
    return path


def archive_path(session: SessionContext) -> Path:
    return managed_file(session, session.session_id, "conversation.jsonl")


def workspace_lock_path(work_dir: Path, checkout: str, name: str) -> Path:
    parts = (".locks", "worktrees", checkout) if checkout else (".locks",)
    return session_path(work_dir, *parts, name)


def workspace_pending_owner(work_dir: Path, checkout: str = "") -> str | None:
    try:
        owner = (
            workspace_lock_path(work_dir, checkout, "workspace.pending")
            .read_text(encoding="ascii")
            .strip()
        )
    except FileNotFoundError:
        return None
    if not SESSION_ID.fullmatch(owner):
        raise OSError("待结算会话标识无效")
    return owner


def has_pending_workspace(session: SessionContext) -> bool:
    if workspace_pending_owner(session.work_dir) == session.session_id:
        return True
    journal = session_path(session.work_dir, session.session_id, "worktree-checkpoints")
    return journal.exists() and any(
        session_path(
            session.work_dir,
            session.session_id,
            "worktree-checkpoints",
            entry.name,
            "pending.json",
        ).exists()
        for entry in journal.iterdir()
    )


def lock_session(session: SessionContext) -> FileLock | None:
    # Also validates the ID of contexts constructed directly by a caller.
    SessionContext.open(session.work_dir, session.session_id)
    return session_lock(session)


def session_lock(session: SessionContext) -> FileLock | None:
    path = managed_file(session, ".locks", session.session_id + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    return try_file_lock(path)


class SessionWriter:
    def __init__(
        self,
        stream: BinaryIO,
        lock: FileLock,
        secrets: tuple[str, ...],
        separator: bool,
    ) -> None:
        self._stream = stream
        self._lock = lock
        self._secrets = secrets
        self._separator = separator
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="session-archive"
        )
        self._submit_lock = Lock()
        self._closing: Future[None] | None = None
        self._failed = False

    @classmethod
    def open(
        cls,
        session: SessionContext,
        *,
        secrets: tuple[str, ...] = (),
        existing_only: bool = False,
    ) -> SessionWriter | None:
        lock = lock_session(session)
        if lock is None:
            return None
        try:
            stream = archive_path(session).open("r+b" if existing_only else "a+b")
            try:
                separator = False
                if stream.seek(0, os.SEEK_END):
                    stream.seek(-1, os.SEEK_END)
                    separator = stream.read(1) != b"\n"
                return cls(stream, lock, secrets, separator)
            except BaseException:
                stream.close()
                raise
        except BaseException:
            lock.close()
            raise

    def update_secrets(self, secrets: tuple[str, ...]) -> None:
        self._secrets = secrets

    def _write(self, record: Record) -> None:
        self._write_record(record, True)

    def _write_record(self, record: Record, required: bool) -> None:
        if self._failed:
            raise OSError("会话存档已停止写入")
        line = _encode(record, self._secrets)
        if self._separator:
            line = b"\n" + line
        previous_end = None if required else self._stream.seek(0, os.SEEK_END)
        try:
            if self._stream.write(line) != len(line):
                raise OSError("会话存档写入不完整")
            self._stream.flush()
            os.fsync(self._stream.fileno())
        except OSError:
            if previous_end is None:
                self._failed = True
            else:
                try:
                    self._stream.seek(previous_end)
                    self._stream.truncate()
                    self._stream.flush()
                    os.fsync(self._stream.fileno())
                except OSError:
                    self._failed = True
            raise
        self._separator = False

    def _submit(self, record: Record, *, required: bool = True) -> Future[None]:
        with self._submit_lock:
            if self._closing is not None:
                raise OSError("会话存档已关闭")
            record = deepcopy(record)
            if required:
                return self._executor.submit(self._write, record)
            return self._executor.submit(self._write_record, record, False)

    def append(self, record: Record) -> None:
        self._submit(record).result()

    async def append_async(self, record: Record) -> None:
        await self._append_async(record, required=True)

    async def append_optional_async(self, record: Record) -> None:
        await self._append_async(record, required=False)

    async def _append_async(self, record: Record, *, required: bool) -> None:
        write = asyncio.wrap_future(self._submit(record, required=required))
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            # The queued write still belongs to this archive after its observer leaves.
            write.add_done_callback(
                lambda done: done.exception() if not done.cancelled() else None
            )
            raise

    def _release(self) -> None:
        try:
            self._stream.close()
        finally:
            self._lock.close()

    async def aclose(self) -> None:
        with self._submit_lock:
            if self._closing is None:
                self._closing = self._executor.submit(self._release)
                self._executor.shutdown(wait=False)
            closing = self._closing
        await asyncio.shield(asyncio.wrap_future(closing))
