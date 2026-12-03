from datetime import UTC, datetime, timedelta

from .models import Worktree, WorktreeError
from .slug import TEMPORARY

STALE_AFTER = timedelta(hours=24)


def stale(tree: Worktree, now: datetime) -> bool:
    if (
        tree.manual
        or tree.team_owner
        or tree.retained
        or tree.incomplete
        or not TEMPORARY.fullmatch(tree.name)
    ):
        return False
    try:
        last = max(
            datetime.fromisoformat(tree.touched),
            datetime.fromtimestamp(tree.path.stat().st_mtime, UTC),
        )
    except (OSError, ValueError, TypeError, OverflowError):
        return False
    return now - last >= STALE_AFTER


def cleanup_error(error: WorktreeError) -> str:
    return f"保留工作树。{error}"
