from pathlib import Path
from typing import Protocol

from .models import Worktree, WorktreeError


class Git(Protocol):
    async def __call__(self, cwd: Path, *args: str) -> str: ...


async def tip_and_status(tree: Worktree, git: Git) -> tuple[str, set[str]]:
    tip = (await git(tree.path, "rev-parse", "--verify", "HEAD")).strip()
    changed = await git(
        tree.path, "status", "--porcelain=v1", "-z", "--untracked-files=all"
    )
    if changed:
        raise WorktreeError("工作树有未提交的变更。")
    ignored = await git(
        tree.path, "ls-files", "-z", "--others", "--ignored", "--exclude-standard"
    )
    return tip, set(ignored.rstrip("\0").split("\0")) - {""}


async def protected_tip(tree: Worktree, git: Git) -> str:
    tip, ignored = await tip_and_status(tree, git)
    if ignored:
        raise WorktreeError("工作树含忽略文件。")
    if tip != tree.base_commit:
        raise WorktreeError("工作树的提交与创建基准不同。")
    refs = await git(
        tree.path,
        "for-each-ref",
        f"--contains={tip}",
        "--format=%(refname)",
        "refs/heads",
        "refs/remotes",
        "refs/tags",
    )
    if not set(refs.splitlines()) - {f"refs/heads/{tree.branch}"}:
        raise WorktreeError("创建基准只由当前工作树的分支持有。")
    return tip
