import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from zhisway.compact.state import SessionContext, session_path
from zhisway.storage import atomic_write_text

from .manager import Manager, git
from .models import Worktree, WorktreeError
from .slug import flatten


@dataclass(frozen=True, slots=True)
class Selection:
    name: str
    tree_id: str
    git_common: str
    path: str
    original: str
    original_branch: str
    original_head: str

    @classmethod
    async def capture(
        cls, manager: Manager, session: SessionContext, tree: Worktree, original: Path
    ) -> "Selection":
        if session.checkout_id:
            raise WorktreeError("请先退出当前工作树。")
        head = await manager.capture(original)
        branch = (await git(original, "rev-parse", "--abbrev-ref", "HEAD")).strip()
        return cls(
            tree.name,
            tree.id,
            str(manager.common),
            str(tree.path),
            str(original),
            branch,
            head,
        )

    @staticmethod
    def location(session: SessionContext) -> Path:
        return session_path(session.work_dir, session.session_id, "worktree.json")

    def save(self, session: SessionContext) -> None:
        atomic_write_text(
            self.location(session), json.dumps(asdict(self), ensure_ascii=True) + "\n"
        )

    @classmethod
    def load(cls, session: SessionContext) -> "Selection | None":
        try:
            raw = json.loads(cls.location(session).read_text(encoding="utf-8"))
            selection = cls(**raw)
            if (
                not all(isinstance(value, str) for value in asdict(selection).values())
                or not re.fullmatch(r"[0-9a-f]{32}", selection.tree_id)
                or not Path(selection.path).is_absolute()
                or Path(selection.original) != session.work_dir
            ):
                raise ValueError
            flatten(selection.name)
            return selection
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError, RuntimeError) as error:
            raise WorktreeError("会话工作树记录无法读取或已损坏。") from error

    async def acquire(self, manager: Manager, *, exclusive: bool = True) -> Worktree:
        if Path(self.git_common) != manager.common:
            raise WorktreeError("会话的工作树属于不同的仓库。")
        tree = manager.find(self.name)
        if Path(self.path) != tree.path:
            raise WorktreeError("会话的工作树路径已变化。")
        return await manager.acquire(
            self.name, exclusive=exclusive, retain=True, expected_id=self.tree_id
        )

    @classmethod
    def clear(cls, session: SessionContext) -> None:
        cls.location(session).unlink(missing_ok=True)
