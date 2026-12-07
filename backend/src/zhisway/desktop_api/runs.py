import asyncio
from collections import deque
from dataclasses import dataclass, field
from time import monotonic_ns
from typing import Any

from ..agent.event import ApprovalRequest
from ..llm import mask_credentials
from ..permission import Mode
from .run_changes import RunChanges


class TextRedactor:
    def __init__(self, secrets: tuple[str, ...]) -> None:
        self.secrets = tuple(secret for secret in secrets if secret)
        self.tail = ""

    def push(self, text: str) -> str:
        pending = mask_credentials(self.tail + text, self.secrets)
        maximum = min(len(pending), max(map(len, self.secrets), default=1) - 1)
        split = len(pending)
        for length in range(maximum, 0, -1):
            if any(secret.startswith(pending[-length:]) for secret in self.secrets):
                split -= length
                break
        self.tail = pending[split:]
        return pending[:split]

    def flush(self) -> str:
        text, self.tail = self.tail, ""
        return text


@dataclass
class Approval:
    request: ApprovalRequest
    display: dict[str, Any]
    decision: str | None = None


@dataclass
class Run:
    workspace_id: str
    session_id: str
    id: str
    question: str
    model: int
    mode: Mode = field(default=Mode.DEFAULT, kw_only=True)
    buffer_size: int = 256
    status: str = "running"
    outcome: str | None = None
    model_name: str = ""
    message: str = ""
    saved: bool = True
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    approvals: dict[str, Approval] = field(default_factory=dict)
    timeline: list[dict] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)
    task: asyncio.Task | None = None
    sequence: int = 0
    effects_possible: bool = False
    events: deque = field(init=False)
    changes: RunChanges = field(init=False)
    _started_ns: int | None = field(default=None, init=False, repr=False)
    _finished_elapsed_ms: int | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self.events = deque(maxlen=self.buffer_size)
        self.changes = RunChanges(self.id)

    def emit(self, kind: str, **payload: Any) -> None:
        if kind == "run.started":
            if self._started_ns is None:
                self._started_ns = monotonic_ns()
            payload["elapsed_ms"] = 0
        elif kind == "run.finished":
            self._finished_elapsed_ms = self._elapsed_ms()
            payload["elapsed_ms"] = self._finished_elapsed_ms
        self.sequence += 1
        event = {
            "seq": self.sequence,
            "workspace_id": self.workspace_id,
            "session_id": self.session_id,
            "run_id": self.id,
            "type": kind,
            **payload,
        }
        self.events.append(event)
        self.project(event)
        signal, self.changed = self.changed, asyncio.Event()
        signal.set()

    def project(self, event: dict) -> None:
        kind = event["type"]
        if (
            kind in {"assistant.delta", "reasoning.delta"}
            and self.timeline
            and self.timeline[-1]["type"] == kind
        ):
            entry = self.timeline[-1]
            self.timeline[-1] = {**entry, "text": entry["text"] + event["text"]}
        elif kind not in {
            "run.started",
            "run.stopping",
            "run.finished",
            "usage",
            "file.change",
            "file.coverage",
        }:
            self.timeline.append(event)

    def expired(self, after: int) -> bool:
        return bool(self.events and after < self.events[0]["seq"] - 1)

    def _elapsed_ms(self) -> int:
        if self._finished_elapsed_ms is not None:
            return self._finished_elapsed_ms
        if self._started_ns is None:
            return 0
        return (monotonic_ns() - self._started_ns) // 1_000_000

    def snapshot(self) -> dict:
        return {
            "id": self.id,
            "workspace_id": self.workspace_id,
            "session_id": self.session_id,
            "status": self.status,
            "outcome": self.outcome,
            "elapsed_ms": self._elapsed_ms(),
            "last_seq": self.sequence,
            "model": self.model_name,
            "mode": str(self.mode),
            "message": self.message,
            "saved": self.saved,
            "effects_possible": self.effects_possible,
            "changes": list(self.changes.rows.values()),
            "changes_incomplete": self.changes.incomplete,
            "timeline": list(self.timeline),
            "pending": [
                item.display
                for item in self.approvals.values()
                if item.decision is None
            ],
        }
