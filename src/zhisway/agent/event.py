from asyncio import Future
from dataclasses import dataclass
from enum import Enum

from ..compact.compact import CompactEvent
from ..llm import Usage
from ..permission import Outcome
from ..session import Outcome as TurnOutcome
from ..subagent.tasks import TaskRun
from ..tool import Result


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


@dataclass
class Event:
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
