from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from .writer import Record

RewindMode = Literal["files", "conversation", "both"]


@dataclass(frozen=True, slots=True)
class Checkpoint:
    identifier: str
    label: str
    timestamp: int
    file_head: str
    conversation_available: bool


def checkpoint_record(label: str, file_head: str = "") -> Record:
    label = " ".join(label.split())[:72]
    return Record(
        "checkpoint",
        checkpoint_id=uuid4().hex[:12],
        label=label,
        file_head=file_head,
    )


def rewind_record(
    checkpoint_id: str,
    mode: RewindMode,
    transaction_id: str | None = None,
) -> Record:
    return Record(
        "rewind",
        checkpoint_id=checkpoint_id,
        rewind_mode=mode,
        transaction_id=transaction_id or uuid4().hex,
    )
