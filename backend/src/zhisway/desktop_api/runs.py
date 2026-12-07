import asyncio
from collections import deque
from dataclasses import dataclass, field
from time import monotonic_ns
from typing import Any, Literal
from uuid import uuid4

from ..agent.event import ApprovalRequest, Phase, ToolEvent
from ..llm import mask_credentials
from ..llm.call_log import ModelCallFinished, ModelCallStatus, RequestPurpose
from ..permission import Mode
from ..session import Origin
from .run_changes import RunChanges
from .run_trace import RunTrace

_SAFE_TOOL_ERRORS = frozenset(
    {
        "未知工具",
        "工具参数必须是有效的 JSON 对象",
        "工具没有访问权限",
        "工具的系统操作失败",
        "工具的参数不能用于当前操作",
        "找不到可读取的文件，或目标是目录",
        "读取期间文件发生变化，请重新读取",
        "无法读取二进制文件",
        "读取范围包含无效的 UTF-8 文本",
        "文件包含无效的 UTF-8 文本",
        "未找到匹配的内容",
        "批准的文件路径已变化",
        "搜索目录不存在或不可访问",
        "无效的文件匹配模式",
        "正则表达式无效",
        "命令不能为空",
    }
)


def _tool_trace_error(tool: ToolEvent, status: str) -> str | None:
    if status == "denied":
        return "工具调用未获批准。"
    if status != "failed" or tool.result is None:
        return None
    if tool.result.exit_code not in (None, 0):
        return f"退出码 {tool.result.exit_code}"
    if tool.result.content in _SAFE_TOOL_ERRORS:
        return tool.result.content
    return "工具执行失败。"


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
    origin: Origin = field(default="user", kw_only=True)
    operation: Literal["compact"] | None = field(default=None, kw_only=True)
    main_session_id: str | None = field(default=None, kw_only=True)
    trace: RunTrace | None = field(default=None, kw_only=True, repr=False)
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
    subagent: dict | None = None
    stats: dict | None = None
    events: deque = field(init=False)
    changes: RunChanges = field(init=False)
    _started_ns: int | None = field(default=None, init=False, repr=False)
    _finished_elapsed_ms: int | None = field(default=None, init=False, repr=False)
    _trace_tools: dict[tuple[str, str], tuple[str, str | None]] = field(
        default_factory=dict, init=False, repr=False
    )

    def __post_init__(self) -> None:
        self.events = deque(maxlen=self.buffer_size)
        self.changes = RunChanges(self.id)

    def observe_model_call(
        self, model: str, purpose: RequestPurpose, continuation: bool
    ) -> ModelCallFinished | None:
        trace = self.trace
        if trace is None or self.status == "finished":
            return None
        step_id = uuid4().hex
        trace.begin_step(
            step_id,
            kind="model",
            name=model,
            purpose=purpose,
            continuation=continuation,
        )

        def finish(
            status: ModelCallStatus,
            elapsed_ms: int,
            error: str | None,
            stage: str | None,
        ) -> None:
            trace.end_step(
                step_id,
                status=status,
                duration_ms=elapsed_ms,
                error=error,
                error_stage=stage,
            )

        return finish

    def trace_tool(self, tool: ToolEvent) -> None:
        if self.trace is None:
            return
        key = tool.call_id, tool.name
        if tool.phase is Phase.START:
            step_id = uuid4().hex
            self._trace_tools[key] = step_id, tool.file_path
            self.trace.begin_step(
                step_id, kind="tool", name=tool.name, target=tool.file_path
            )
            return
        pending = self._trace_tools.pop(key, None)
        if pending is None:
            return
        step_id, _ = pending
        status = tool.status or (
            "failed" if tool.result is not None and tool.result.is_error else "success"
        )
        if status == "succeeded":
            status = "success"
        duration = None if tool.execution_ns is None else tool.execution_ns // 1_000_000
        self.trace.end_step(
            step_id,
            status=status,
            duration_ms=duration,
            error=_tool_trace_error(tool, status),
        )

    def trace_approval(self, approval_id: str, request: ApprovalRequest) -> None:
        if self.trace is None:
            return
        tool = self._trace_tools.get((request.call_id, request.name))
        self.trace.begin_step(
            approval_id,
            kind="approval",
            name=request.name,
            target=tool[1] if tool else None,
        )

    def settle_approval(self, approval_id: str, decision: str) -> None:
        if self.trace is not None:
            status = {"deny": "denied", "cancelled": "cancelled"}.get(
                decision, "success"
            )
            self.trace.end_step(approval_id, status=status)
        self.emit("approval.settled", approval_id=approval_id, decision=decision)

    def emit(
        self, kind: str, *, trace_error: str | None = None, **payload: Any
    ) -> None:
        if kind == "run.started":
            if self._started_ns is None:
                self._started_ns = monotonic_ns()
                if self.trace is not None:
                    self.trace.start()
            payload["elapsed_ms"] = 0
        elif kind == "run.finished":
            self._finished_elapsed_ms = self._elapsed_ms()
            payload["elapsed_ms"] = self._finished_elapsed_ms
            if self.trace is not None:
                self.trace.finish(
                    payload["outcome"],
                    duration_ms=self._finished_elapsed_ms,
                    error=trace_error,
                )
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
        if kind == "subagent.state":
            self.subagent = event["task"]
        elif (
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
        snapshot = {
            "id": self.id,
            "workspace_id": self.workspace_id,
            "session_id": self.session_id,
            "status": self.status,
            "outcome": self.outcome,
            "elapsed_ms": self._elapsed_ms(),
            "last_seq": self.sequence,
            "model": self.model_name,
            "mode": str(self.mode),
            "origin": self.origin,
            "message": self.message,
            "saved": self.saved,
            "effects_possible": self.effects_possible,
            "subagent": self.subagent,
            "changes": list(self.changes.rows.values()),
            "changes_incomplete": self.changes.incomplete,
            "timeline": list(self.timeline),
            "pending": [
                item.display
                for item in self.approvals.values()
                if item.decision is None
            ],
        }
        if self.operation is not None:
            snapshot["operation"] = self.operation
        if self.stats is not None:
            snapshot["stats"] = self.stats
        return snapshot
