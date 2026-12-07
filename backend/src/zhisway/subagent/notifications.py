import json
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TaskNotice:
    key: tuple[str, int]
    text: str
    owner: str = ""


class TaskNoticeQueue:
    def __init__(self) -> None:
        self._pending: dict[tuple[str, int], TaskNotice] = {}

    def add(
        self,
        task_id: str,
        round_number: int,
        status: str,
        body: str,
        *,
        owner: str = "",
    ) -> None:
        key = (task_id, round_number)
        content = body.encode("utf-8")[:2048].decode("utf-8", errors="ignore")
        data = (
            json.dumps(
                {
                    "task_id": task_id,
                    "round": round_number,
                    "status": status,
                    "result": content,
                },
                ensure_ascii=False,
            )
            .replace("<", r"\u003c")
            .replace(">", r"\u003e")
        )
        self._pending[key] = TaskNotice(
            key, f"<task-notification>\n{data}\n</task-notification>", owner
        )

    def select(self, budget: int) -> tuple[TaskNotice, ...]:
        result = []
        for item in self._pending.values():
            budget -= len(item.text.encode("utf-8")) + (2 if result else 0)
            if budget < 0:
                break
            result.append(item)
        return tuple(result)

    def consume(self, items: tuple[TaskNotice, ...]) -> None:
        for item in items:
            self._pending.pop(item.key, None)

    def discard(self, task_id: str) -> None:
        self._pending = {
            key: item for key, item in self._pending.items() if key[0] != task_id
        }

    def discard_turns(self, surviving: set[str]) -> None:
        self._pending = {
            key: item
            for key, item in self._pending.items()
            if not item.owner or item.owner in surviving
        }
