"""Remove session histories under the same lock as opening and recovery."""

import os
import shutil
from pathlib import Path

from ..compact.state import SESSION_ID, SessionContext, session_path
from .load import load_session
from .writer import session_lock, workspace_pending_owner


class SessionBusy(OSError):
    pass


def remove_session(session: SessionContext) -> bool:
    original = session.session_dir
    tombstone = session_path(session.work_dir, ".deleting", session.session_id)
    lock = session_lock(session)
    if lock is None:
        raise SessionBusy("该会话正被其他终端占用。")
    try:
        if not tombstone.is_dir():
            SessionContext.open(session.work_dir, session.session_id)
            if load_session(session).title is None:
                raise ValueError("找不到可删除的会话。")
            if (
                workspace_pending_owner(session.work_dir) == session.session_id
                or session_path(
                    session.work_dir, session.session_id, "checkpoints", "pending.json"
                ).exists()
            ):
                raise SessionBusy("该会话有待结算的回退事务。")
            tombstone.parent.mkdir(exist_ok=True)
            os.replace(original, tombstone)
        try:
            shutil.rmtree(tombstone)
        except OSError:
            return False
        return True
    finally:
        lock.close()


def cleanup_deleted(work_dir: Path) -> None:
    try:
        paths = tuple(session_path(work_dir, ".deleting").iterdir())
    except (OSError, RuntimeError):
        return
    for path in paths:
        if SESSION_ID.fullmatch(path.name):
            try:
                remove_session(SessionContext(work_dir, path.name))
            except (OSError, RuntimeError, ValueError):
                continue
