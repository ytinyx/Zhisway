import logging
import shutil
from pathlib import Path
from time import time

from ..compact.state import SessionContext
from .list import candidates
from .load import load_session
from .manage import cleanup_deleted
from .presentation import SessionPresentation, presentation_lock
from .writer import has_pending_workspace, lock_session

logger = logging.getLogger(__name__)


def _expired(session: SessionContext, cutoff: int) -> bool:
    if (
        (session.session_dir / "team-member").exists()
        or SessionPresentation.load(session).archived
        or has_pending_workspace(session)
        or (session.session_dir / "checkpoints" / "pending.json").exists()
    ):
        return False
    loaded = load_session(session)
    return (
        loaded.title is not None
        and loaded.last_activity is not None
        and loaded.last_activity < cutoff
    )


def cleanup_sessions(work_dir: Path, *, now: int | None = None) -> int:
    cleanup_deleted(work_dir)
    cutoff = (int(time()) if now is None else now) - 30 * 86400
    removed = 0
    for session in candidates(work_dir):
        try:
            if not _expired(session, cutoff):
                continue
            presentation = presentation_lock(session)
            if presentation is None:
                continue
            try:
                lock = lock_session(session)
                if lock is None:
                    continue
                try:
                    if _expired(session, cutoff):
                        shutil.rmtree(session.session_dir)
                        removed += 1
                finally:
                    lock.close()
            finally:
                presentation.close()
        except (OSError, RuntimeError) as error:
            logger.debug(
                "无法清理会话 %s (%s)", session.session_id, type(error).__name__
            )
    return removed
