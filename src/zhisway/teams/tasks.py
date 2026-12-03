from dataclasses import asdict, dataclass, field
from pathlib import Path

from .models import TeamError, identifier
from .persistence import locked, read, write

STATUSES = frozenset({"pending", "in_progress", "blocked", "completed"})


@dataclass(slots=True)
class SharedTask:
    id: str
    title: str
    description: str = ""
    status: str = "pending"
    assignee: str = ""
    blocked_by: list[str] = field(default_factory=list)
    blocks: list[str] = field(default_factory=list)
    required_commits: list[str] = field(default_factory=list)
    result: dict = field(default_factory=dict)


def _task(items: dict[str, SharedTask], task_id: str) -> SharedTask:
    if task_id not in items:
        raise TeamError("找不到共享任务。")
    return items[task_id]


def _ready(items: dict[str, SharedTask], task: SharedTask) -> bool:
    return all(_task(items, dep).status == "completed" for dep in task.blocked_by)


class TaskBoard:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = path.with_suffix(".lock")

    def _load(self) -> dict[str, SharedTask]:
        try:
            return {
                row["id"]: SharedTask(**row)
                for row in read(self.path, {"tasks": []})["tasks"]
            }
        except (KeyError, TypeError) as error:
            raise TeamError("共享任务板损坏。") from error

    def _save(self, items: dict[str, SharedTask]) -> None:
        for task in items.values():
            task.blocks.clear()
        incoming = {task.id: len(task.blocked_by) for task in items.values()}
        for task in items.values():
            for dep in task.blocked_by:
                _task(items, dep).blocks.append(task.id)
        free = [uid for uid, count in incoming.items() if not count]
        count = 0
        while free:
            task = items[free.pop()]
            count += 1
            for child in task.blocks:
                incoming[child] -= 1
                if incoming[child] == 0:
                    free.append(child)
        if count != len(items):
            raise TeamError("共享任务存在循环依赖。")
        write(self.path, {"tasks": [asdict(item) for item in items.values()]})

    def create(
        self,
        title: str,
        *,
        description: str = "",
        assignee: str = "",
        blocked_by: list[str] | None = None,
        required_commits: list[str] | None = None,
    ) -> SharedTask:
        if not isinstance(title, str) or not title.strip():
            raise TeamError("共享任务需要标题。")
        with locked(self.lock):
            items = self._load()
            while (uid := "task_" + identifier()[:6]) in items:
                pass
            task = SharedTask(
                uid,
                title,
                description,
                assignee=assignee,
                blocked_by=list(dict.fromkeys(blocked_by or [])),
                required_commits=required_commits or [],
            )
            items[uid] = task
            self._save(items)
            return task

    def get(self, task_id: str) -> SharedTask:
        return _task(self._load(), task_id)

    def ready(self, task_id: str) -> bool:
        items = self._load()
        return _ready(items, _task(items, task_id))

    def list(self, status: str | None = None) -> list[dict]:
        items = self._load()
        if status is not None and status not in STATUSES:
            raise TeamError("共享任务状态无效。")
        return [
            {**asdict(task), "is_ready": _ready(items, task)}
            for task in items.values()
            if status in (None, task.status)
        ]

    def update(
        self,
        task_id: str,
        actor: str,
        *,
        status: str | None = None,
        assignee: str | None = None,
        add_blocked_by: list[str] | None = None,
        add_blocks: list[str] | None = None,
        remove_blocked_by: list[str] | None = None,
        remove_blocks: list[str] | None = None,
        title: str | None = None,
        description: str | None = None,
        required_commits: list[str] | None = None,
        result: dict | None = None,
        verified_commits: list[str] | None = None,
    ) -> SharedTask:
        with locked(self.lock):
            items = self._load()
            task = _task(items, task_id)
            if actor != "lead" and (
                task.assignee not in ("", actor)
                or task.assignee == ""
                and status != "in_progress"
                or task.status in ("pending", "blocked")
                and status == "completed"
                or assignee not in (None, actor)
                or (task.status == "completed" and status != "completed")
            ):
                raise TeamError("成员只能更新自己可领取或负责的任务。")
            if actor != "lead" and any(
                value is not None
                for value in (
                    add_blocked_by,
                    add_blocks,
                    remove_blocked_by,
                    remove_blocks,
                    required_commits,
                )
            ):
                raise TeamError("只有 Lead 可以调整依赖和交付前置条件。")
            if status is not None and status not in STATUSES:
                raise TeamError("共享任务状态无效。")
            if assignee is not None:
                task.assignee = assignee
            task.blocked_by = [
                entry
                for entry in dict.fromkeys([*task.blocked_by, *(add_blocked_by or [])])
                if entry not in (remove_blocked_by or [])
            ]
            for child in add_blocks or []:
                other = _task(items, child)
                if task_id not in other.blocked_by:
                    other.blocked_by.append(task_id)
            for child in remove_blocks or []:
                other = _task(items, child)
                other.blocked_by = [uid for uid in other.blocked_by if uid != task_id]
            if title is not None:
                task.title = title
            if description is not None:
                task.description = description
            if required_commits is not None:
                task.required_commits = list(dict.fromkeys(required_commits))
            if status == "in_progress":
                if task.status not in ("pending", "blocked"):
                    raise TeamError("任务已被领取或已完成。")
                if not _ready(items, task) or set(task.required_commits) - set(
                    verified_commits or []
                ):
                    raise TeamError("任务依赖或代码交付尚未就绪。")
                task.assignee = task.assignee or actor
            if status is not None:
                task.status = status
            if result is not None:
                task.result = result
            self._save(items)
            return task
