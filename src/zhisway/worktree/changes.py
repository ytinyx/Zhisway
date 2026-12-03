from pathlib import Path
from typing import Protocol

from .models import Worktree, WorktreeError
from .setup import proof


class Git(Protocol):
    async def __call__(self, cwd: Path, *args: str) -> str: ...


async def tip_and_status(tree: Worktree, git: Git) -> tuple[str, set[str]]:
    tip = (await git(tree.path, "rev-parse", "--verify", "HEAD")).strip()
    changed = await git(
        tree.path, "status", "--porcelain=v1", "-z", "--untracked-files=no"
    )
    if changed:
        raise WorktreeError("工作树有未提交的变更。")
    ignored = await git(
        tree.path, "ls-files", "-z", "--others", "--ignored", "--exclude-standard"
    )
    untracked = await git(tree.path, "ls-files", "-z", "--others", "--exclude-standard")
    return tip, set((ignored + untracked).split("\0")) - {""}


async def protected_tip(tree: Worktree, git: Git) -> str:
    tip, ignored = await tip_and_status(tree, git)
    try:
        if ignored - tree.prepared.keys() or any(
            proof(tree.path, key) != expected for key, expected in tree.prepared.items()
        ):
            raise WorktreeError("工作树含用户创建或修改的本地文件。")
    except OSError as error:
        raise WorktreeError("无法核对工作树的本地文件。") from error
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
