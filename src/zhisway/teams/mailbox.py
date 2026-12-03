from dataclasses import asdict, dataclass, field
from pathlib import Path
from time import time

from .models import TeamError, identifier, key
from .persistence import locked, read, write


@dataclass(frozen=True, slots=True)
class Message:
    id: str
    sender: str
    recipient: str
    kind: str
    summary: str
    content: str
    created: float
    payload: dict = field(default_factory=dict)
    delivered: bool = False


class Mailbox:
    def __init__(self, directory: Path) -> None:
        self.directory = directory / "mailbox"

    def _path(self, recipient: str) -> Path:
        return self.directory / f"{key(recipient)}.json"

    def _read(self, path: Path) -> list[Message]:
        try:
            return [
                Message(**data) for data in read(path, {"messages": []})["messages"]
            ]
        except (KeyError, TypeError) as error:
            raise TeamError("团队邮箱记录损坏。") from error

    def send(
        self,
        sender: str,
        recipient: str,
        kind: str,
        summary: str,
        content: str,
        *,
        payload: dict | None = None,
        message_id: str | None = None,
    ) -> Message:
        key(sender)
        path = self._path(recipient)
        item = Message(
            message_id or identifier(),
            sender,
            recipient,
            kind,
            summary,
            content,
            time(),
            payload or {},
        )
        with locked(path.with_suffix(".lock")):
            entries = self._read(path)
            for prior in entries:
                if prior.id == item.id:
                    return prior
            write(path, {"messages": [asdict(row) for row in [*entries, item]]})
        return item

    def unread(self, recipient: str) -> list[Message]:
        return [
            item for item in self._read(self._path(recipient)) if not item.delivered
        ]

    def ack(self, recipient: str, ids: list[str]) -> None:
        if not ids:
            return
        path = self._path(recipient)
        with locked(path.with_suffix(".lock")):
            entries = self._read(path)
            accepted = set(ids)
            write(
                path,
                {
                    "messages": [
                        {
                            **asdict(item),
                            "delivered": item.delivered or item.id in accepted,
                        }
                        for item in entries
                    ]
                },
            )
