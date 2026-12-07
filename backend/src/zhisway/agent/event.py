from asyncio import Future
from dataclasses import dataclass, field
from enum import Enum
from typing import Literal

from ..compact.compact import CompactEvent
from ..llm import Usage
from ..permission import Outcome
from ..session import Outcome as TurnOutcome
from ..subagent.tasks import TaskRun
from ..tool import Result

ToolStatus = Literal["succeeded", "failed", "denied", "cancelled"]


class Phase(Enum):
    START = "start"
    END = "end"


@dataclass
class ToolEvent:
    phase: Phase
    name: str
    args_preview: str
    result: Result | None = None
    call_id: str = ""
    status: ToolStatus | None = None
    file_path: str | None = None
    execution_ns: int | None = field(default=None, kw_only=True)


@dataclass
class ApprovalRequest:
    name: str
    args_preview: str
    reason: str
    respond: Future[Outcome]
    details: str = ""
    allow_forever: bool = True
    task_id: str = ""
    call_id: str = ""
    allow_rule: str = ""
    operation_dir: str = ""


@dataclass(frozen=True)
class ModelCallTiming:
    elapsed_ns: int
    first_token_ns: int | None = None


@dataclass
class Event:
    public_reasoning: str = field(default="", repr=False, kw_only=True)
    text: str = ""
    tool: ToolEvent | None = None
    done: bool = False
    err: Exception | None = None
    usage: Usage | None = None
    iter: int = 0
    notice: str = ""
    approval: ApprovalRequest | None = None
    compact: CompactEvent | None = None
    outcome: TurnOutcome | None = None
    foreground_task: TaskRun | None = None
    model_call: ModelCallTiming | None = field(default=None, kw_only=True)
