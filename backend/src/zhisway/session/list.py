import logging
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from ..compact.state import SESSION_ID, SessionContext, session_path
from .load import load_session
from .presentation import SessionPresentation
from .writer import archive_path

logger = logging.getLogger(__name__)
SIDE_CHAT_MARKER = "desktop-side-chat.json"


@dataclass(frozen=True)
class SessionInfo:
    session_id: str
    title: str
    model: str | None
    modified_at: float
    size_bytes: int
    archived: bool = False


def candidates(work_dir: Path) -> Iterator[SessionContext]:
    try:
        entries = list(session_path(work_dir).iterdir())
    except FileNotFoundError:
        return
    except (OSError, RuntimeError) as error:
        logger.debug("无法扫描会话目录 (%s)", type(error).__name__)
        return
    for entry in entries:
        if not SESSION_ID.fullmatch(entry.name):
            continue
        try:
            yield SessionContext.open(work_dir, entry.name)
        except (OSError, RuntimeError, ValueError) as error:
            logger.debug("跳过会话 %s (%s)", entry.name, type(error).__name__)


def session_info(
    session: SessionContext, presentation: SessionPresentation
) -> SessionInfo | None:
    loaded = load_session(session)
    if loaded.title is None:
        return None
    stat = archive_path(session).stat()
    return SessionInfo(
        session.session_id,
        presentation.title or loaded.title,
        loaded.model,
        stat.st_mtime,
        stat.st_size,
        presentation.archived,
    )


def list_sessions(work_dir: Path, *, archived: bool | None = None) -> list[SessionInfo]:
    result = []
    for session in candidates(work_dir):
        try:
            if any(
                (session.session_dir / marker).exists()
                for marker in ("team-member", SIDE_CHAT_MARKER)
            ):
                continue
            presentation = (
                SessionPresentation()
                if archived is None
                else SessionPresentation.load(session)
            )
            if archived is not None and presentation.archived != archived:
                continue
            if info := session_info(session, presentation):
                result.append(info)
        except (OSError, RuntimeError) as error:
            logger.debug("跳过会话 %s (%s)", session.session_id, type(error).__name__)
    return sorted(
        result, key=lambda item: (item.modified_at, item.session_id), reverse=True
    )
