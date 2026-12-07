from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from queue import Queue
from threading import Lock, Thread
from time import perf_counter
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

if TYPE_CHECKING:
    from . import ToolCall

_REDACTED = "[redacted]"
_TOOL_ARGUMENT_FIELDS = {
    "read_file": ("path", "offset", "limit"),
    "write_file": ("path", "content"),
    "edit_file": ("path", "old_string", "new_string"),
    "glob": ("path", "pattern"),
    "grep": ("path", "glob", "pattern"),
    "bash": ("command",),
}
_TEST_COMMANDS = frozenset(
    {
        "python -m unittest",
        "python -m unittest -q",
        "python -m pytest",
        "python -m pytest -q",
        "pytest",
        "pytest -q",
    }
)
_MAX_ARGUMENT_JSON_CHARS = 64 * 1024
_MAX_LOG_TEXT_CHARS = 512


def mask_credentials(text: str, secrets: tuple[str, ...]) -> str:
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            text = text.replace(secret, _REDACTED)
    return text


def _log_text(value: str, secrets: tuple[str, ...]) -> str:
    if len(value) > _MAX_LOG_TEXT_CHARS or (value and not value.isprintable()):
        return _REDACTED
    return mask_credentials(value, secrets)


def diagnostic_path(value: str, secrets: tuple[str, ...]) -> str:
    """Keep relative targets while masking absolute paths and traversal."""
    if len(value) > _MAX_LOG_TEXT_CHARS:
        return _REDACTED
    path = PureWindowsPath(value)
    if path.anchor or ":" in value or ".." in path.parts:
        return _REDACTED
    return _log_text(value, secrets)


def _log_argument(
    tool: str, field: str, value: object, secrets: tuple[str, ...]
) -> str:
    if field in ("offset", "limit"):
        return _log_text(str(value), secrets) if type(value) is int else _REDACTED
    if not isinstance(value, str):
        return _REDACTED
    if field == "command":
        return _log_text(value, secrets) if value in _TEST_COMMANDS else _REDACTED
    if field in ("content", "old_string", "new_string") or (
        tool == "grep" and field == "pattern"
    ):
        return _REDACTED
    return diagnostic_path(value, secrets)


def _reject_json_constant(value: str) -> None:
    raise ValueError("Non-finite JSON number")


def _log_tool_arguments(
    call: ToolCall, secrets: tuple[str, ...]
) -> dict[str, str] | None:
    fields = _TOOL_ARGUMENT_FIELDS.get(call.name)
    if fields is None or len(call.input) > _MAX_ARGUMENT_JSON_CHARS:
        return None
    try:
        values = json.loads(call.input, parse_constant=_reject_json_constant)
    except (ValueError, RecursionError):
        return None
    if not isinstance(values, dict):
        return None
    return {
        field: _log_argument(call.name, field, values[field], secrets)
        for field in fields
        if field in values
    }


RequestPurpose = Literal[
    "chat", "compact", "extract", "recall", "skill_summary", "skill_fork", "subagent"
]
ModelCallStatus = Literal["success", "failed", "cancelled"]
ModelCallFinished = Callable[[ModelCallStatus, int, str | None, str | None], None]
ModelCallObserver = Callable[[str, RequestPurpose, bool], ModelCallFinished | None]
_call_observer: ContextVar[tuple[ModelCallObserver, ModelCallLog | None] | None] = (
    ContextVar("model_call_observer", default=None)
)


@contextmanager
def observe_model_calls(
    observer: ModelCallObserver, *, log: ModelCallLog | None = None
) -> Iterator[None]:
    """Observe request lifecycle metadata in the current task and its children."""
    token = _call_observer.set((observer, log))
    try:
        yield
    finally:
        _call_observer.reset(token)


class ModelCallLog:
    """Write one JSONL file for a single invocation of Zhisway."""

    def __init__(self, work_dir: Path, *, secrets: tuple[str, ...] = ()) -> None:
        self._path = work_dir / ".zhisway" / "logs" / f"model-calls-{uuid4().hex}.jsonl"
        self._secrets = secrets
        self._queue: Queue[tuple[dict[str, object], list[dict[str, Any]] | None] | None]
        self._queue = Queue()
        self._lock = Lock()
        self._worker: Thread | None = None
        self._closed = False

    def update_secrets(self, secrets: tuple[str, ...]) -> None:
        self._secrets = secrets

    def begin(
        self,
        *,
        provider: str,
        protocol: str,
        model: str,
        purpose: RequestPurpose = "chat",
        continuation: bool = False,
    ) -> ModelCall:
        observed = _call_observer.get()
        observer = None
        if observed is not None and (observed[1] is None or observed[1] is self):
            observer = observed[0]
        return ModelCall(
            self,
            provider=provider,
            protocol=protocol,
            model=model,
            purpose=purpose,
            observer=observer,
            continuation=continuation,
        )

    def _enqueue(
        self, row: dict[str, object], messages: list[dict[str, Any]] | None
    ) -> None:
        with self._lock:
            if self._closed:
                return
            if self._worker is None:
                worker = Thread(
                    target=self._write_rows, name="model-call-log", daemon=True
                )
                try:
                    worker.start()
                except RuntimeError:
                    self._closed = True
                    return
                self._worker = worker
            self._queue.put_nowait((row, messages))

    def _write_rows(self) -> None:
        while (item := self._queue.get()) is not None:
            row, messages = item
            try:
                if messages is not None:
                    encoded = json.dumps(
                        messages, ensure_ascii=False, sort_keys=True
                    ).encode("utf-8")
                    row["messages_digest"] = sha256(encoded).hexdigest()[:16]
                self._append(row)
            except (OSError, ValueError):
                # The conversation proceeds even when the log cannot be written.
                continue

    def _append(self, row: dict[str, object]) -> None:
        line = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("ab", buffering=0) as file:
            previous_end = file.tell()
            try:
                if file.write(line) != len(line):
                    raise OSError("Incomplete model log write")
            except OSError:
                with suppress(OSError):
                    file.truncate(previous_end)
                raise

    def close(self) -> None:
        """Give the writer at most half a second to drain at process exit."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            worker = self._worker
            if worker is not None:
                self._queue.put_nowait(None)
        if worker is not None:
            worker.join(timeout=0.5)


class ModelCall:
    """Collect timings and usage for one SDK request."""

    def __init__(
        self,
        log: ModelCallLog,
        *,
        provider: str,
        protocol: str,
        model: str,
        purpose: RequestPurpose,
        observer: ModelCallObserver | None = None,
        continuation: bool = False,
    ) -> None:
        self._report_outcome = (
            observer(model, purpose, continuation) if observer is not None else None
        )
        self._started = perf_counter()
        self._time = datetime.now().astimezone().isoformat(timespec="seconds")
        self._log = log
        self._provider = provider
        self._protocol = protocol
        self._model = model
        self._purpose = purpose
        self._messages: list[dict[str, Any]] | None = None
        self._tool_calls: list[dict[str, str | dict[str, str] | None]] = []
        self._prepare_ms: int | None = None
        self._first_text_ms: int | None = None
        self._prompt_tokens: int | None = None
        self._completion_tokens: int | None = None
        self._final_usage_received = False
        self._finished = False

    def _elapsed_ms(self) -> int:
        return int((perf_counter() - self._started) * 1000)

    def prepared(self, messages: list[dict[str, Any]]) -> None:
        self._prepare_ms = self._elapsed_ms()
        self._messages = deepcopy(messages)

    def record_tool_calls(
        self, calls: Iterable[ToolCall], *, complete: bool = True
    ) -> None:
        self._tool_calls = [
            {
                "name": _log_text(call.name, self._log._secrets),
                "arguments": _log_tool_arguments(call, self._log._secrets)
                if complete
                else None,
            }
            for call in calls
            if isinstance(call.name, str) and call.name
        ]

    def on_text(self) -> None:
        if self._first_text_ms is None:
            self._first_text_ms = self._elapsed_ms()

    def add_usage(
        self,
        prompt_tokens: int | None,
        completion_tokens: int | None,
        *,
        complete: bool = False,
    ) -> None:
        if type(prompt_tokens) is int and prompt_tokens >= 0:
            self._prompt_tokens = prompt_tokens
        if type(completion_tokens) is int and completion_tokens >= 0:
            self._completion_tokens = completion_tokens
        self._final_usage_received |= complete

    def finish(
        self,
        status: ModelCallStatus,
        *,
        error_type: str | None = None,
        error_stage: str | None = None,
    ) -> None:
        if self._finished:
            return
        self._finished = True
        latency_ms = self._elapsed_ms()
        prompt = self._prompt_tokens
        completion = self._completion_tokens
        usage_complete = (
            self._final_usage_received and prompt is not None and completion is not None
        )
        output_rate = None
        if usage_complete and completion is not None and latency_ms > 0:
            output_rate = completion * 1000 / latency_ms

        messages = self._messages
        if status != "success" and error_stage is None:
            if messages is None:
                error_stage = "prepare"
            elif self._first_text_ms is None:
                error_stage = "waiting"
            else:
                error_stage = "streaming"

        error_type = error_type if status == "failed" else None
        if self._report_outcome is not None:
            self._report_outcome(status, latency_ms, error_type, error_stage)

        row = {
            "time": self._time,
            "provider": self._provider,
            "model": self._model,
            "messages_digest": None,
            "n_messages": len(messages) if messages is not None else None,
            "tool_calls": self._tool_calls,
            "tokens": {"prompt_tokens": prompt, "completion_tokens": completion},
            "latency_ms": latency_ms,
            "protocol": self._protocol,
            "purpose": self._purpose,
            "prepare_ms": self._prepare_ms,
            "first_text_ms": self._first_text_ms,
            "usage_complete": usage_complete,
            "output_tokens_per_second": output_rate,
            "status": status,
            "error_type": error_type,
            "error_stage": error_stage,
        }
        self._log._enqueue(row, messages)
