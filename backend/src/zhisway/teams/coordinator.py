import asyncio
import re
from pathlib import Path

from ..worktree.manager import git
from ..worktree.models import WorktreeError
from .models import TeamError

GIT_READ = {
    ("status",),
    ("status", "--short"),
    ("diff",),
    ("diff", "--stat"),
    ("log", "--oneline"),
    ("log", "-1", "--oneline"),
}
REF = re.compile(r"worktree-team-[a-z0-9-]+\+[a-z0-9-]+")
HASH = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")


def command(value: object) -> tuple[str, ...]:
    if not isinstance(value, str) or not re.fullmatch(
        r"git(?: [a-zA-Z0-9+_-]+)+", value.strip()
    ):
        raise TeamError("协调者仅能运行受控 Git 命令。")
    tokens = tuple(value.split()[1:])
    if tokens in GIT_READ or (
        len(tokens) == 2 and tokens[0] == "merge" and REF.fullmatch(tokens[1])
    ):
        return tokens
    raise TeamError("协调者仅能运行受控 Git 命令。")


async def head(root: Path) -> str:
    return (await git(root, "rev-parse", "--verify", "HEAD")).strip()


async def ready_to_merge(root: Path) -> Path:
    git_dir = Path((await git(root, "rev-parse", "--absolute-git-dir")).strip())
    if any(
        (git_dir / name).exists()
        for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "rebase-merge", "rebase-apply")
    ):
        raise TeamError("已有 Git 操作待结算。")
    if await git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all"):
        raise TeamError("集成目标有未提交的改动。")
    return git_dir


async def merge(root: Path, commit: str) -> str:
    if not HASH.fullmatch(commit):
        raise TeamError("无效的交付提交。")
    git_dir = await ready_to_merge(root)
    try:
        return await git(root, "merge", "--no-edit", "--no-ff", commit)
    except (WorktreeError, asyncio.CancelledError) as error:
        if (git_dir / "MERGE_HEAD").is_file():
            paths = (
                await git(root, "diff", "--name-only", "--diff-filter=U", "-z")
            ).strip("\0")
            await git(root, "merge", "--abort")
            if isinstance(error, WorktreeError):
                raise TeamError(
                    "本次合并发生冲突，已回退。冲突文件 " + ", ".join(paths.split("\0"))
                ) from error
        raise
