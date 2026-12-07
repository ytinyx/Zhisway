"""Store desktop titles and archive status independently of conversation records."""

import json
from dataclasses import asdict, dataclass

from ..compact.state import SessionContext
from ..storage import FileLock, atomic_write_text, try_file_lock
from .writer import managed_file


def validate_title(value: str) -> str:
    title = value.strip()
    if not 1 <= len(title) <= 120 or len(title.splitlines()) != 1 or "\0" in title:
        raise ValueError("标题需为 1 至 120 个字符的单行文本。")
    title.encode("utf-8")
    return title


@dataclass(frozen=True)
class SessionPresentation:
    title: str | None = None
    archived: bool = False

    @classmethod
    def load(cls, session: SessionContext) -> "SessionPresentation":
        path = managed_file(session, session.session_id, "desktop-session.json")
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            state = cls(**raw)
            if type(state.archived) is not bool or (
                state.title is not None
                and (
                    not isinstance(state.title, str)
                    or validate_title(state.title) != state.title
                )
            ):
                raise ValueError
        except FileNotFoundError:
            return cls()
        except (TypeError, ValueError, RecursionError) as error:
            raise OSError("会话标题或归档状态无法读取。") from error
        return state

    def save(self, session: SessionContext) -> None:
        path = managed_file(session, session.session_id, "desktop-session.json")
        atomic_write_text(path, json.dumps(asdict(self), ensure_ascii=False) + "\n")


def presentation_lock(session: SessionContext) -> FileLock | None:
    # A live writer can retain its archive lock when the user only changes the title.
    path = managed_file(session, ".locks", session.session_id + ".desktop.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    return try_file_lock(path)
