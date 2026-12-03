import hashlib
import os
import shutil
from collections.abc import Awaitable, Callable
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from tempfile import mkdtemp

from zhisway.config import WorktreeConfig
from zhisway.permission.settings import SettingsError, load_settings

from .models import Worktree, WorktreeError

Git = Callable[..., Awaitable[str]]
LOCAL_SETTINGS = ".zhisway/settings.local.yaml"


def relative(value: str) -> tuple[str, ...]:
    parts = tuple(value.split("/"))
    if "\\" in value or ":" in value or any(part in {"", ".", ".."} for part in parts):
        raise WorktreeError("路径必须是项目内的相对路径。")
    return parts


def local_path(root: Path, value: str, *, leaf_link: bool = False) -> Path:
    parts = relative(value)
    path = root
    for index, part in enumerate(parts):
        path = path / part
        if leaf_link and index == len(parts) - 1 and path.is_symlink():
            continue
        if path.is_symlink() or path.is_junction():
            raise WorktreeError("路径经过链接或重解析点。")
    return path


def proof(root: Path, key: str) -> str:
    path = local_path(root, key, leaf_link=True)
    if path.is_symlink():
        return "link:" + os.readlink(path)
    if path.is_file():
        with path.open("rb") as stream:
            return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
    return ""


def matches(path: tuple[str, ...], pattern: tuple[str, ...]) -> bool:
    if not pattern:
        return not path
    segment, *rest = pattern
    suffix = tuple(rest)
    if segment == "**":
        return any(matches(path[count:], suffix) for count in range(len(path) + 1))
    return bool(path and fnmatchcase(path[0], segment) and matches(path[1:], suffix))


async def _copy(tree: Worktree, key: str) -> None:
    source = local_path(tree.source, key)
    target = local_path(tree.path, key)
    if not source.is_file():
        return
    if target.exists():
        raise WorktreeError("目标文件已存在。")
    target.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as reader, target.open("xb") as writer:
        shutil.copyfileobj(reader, writer)
    tree.prepared[key] = proof(tree.path, key)


async def _settings(tree: Worktree, git: Git) -> None:
    source = local_path(tree.source, LOCAL_SETTINGS)
    if not source.is_file() or await git(tree.source, "ls-files", "--", LOCAL_SETTINGS):
        return
    load_settings(source)
    await _copy(tree, LOCAL_SETTINGS)


async def _hooks(tree: Worktree, git: Git) -> None:
    pairs = await git(tree.source, "config", "--null", "--list")
    values = dict(item.split("\n", 1) for item in pairs.split("\0") if "\n" in item)
    hook = values.get("core.hookspath", "")
    if not hook and (tree.path / ".husky").is_dir():
        hook = ".husky"
    if not hook:
        return
    if values.get("extensions.worktreeconfig", "").lower() not in {
        "true",
        "yes",
        "on",
        "1",
    }:
        raise WorktreeError("需要由用户启用 extensions.worktreeConfig。")
    directory = Path(hook)
    if directory.is_absolute() and directory.is_relative_to(tree.source):
        directory = directory.relative_to(tree.source)
    if not directory.is_absolute():
        target = local_path(tree.path, PurePosixPath(directory).as_posix())
    else:
        target = directory
    if not target.is_dir():
        raise WorktreeError("钩子目录不存在。")
    await git(tree.path, "config", "--worktree", "core.hooksPath", str(directory))


async def _link(tree: Worktree, key: str) -> None:
    if relative(key)[0].casefold() in {".git", ".zhisway"}:
        raise WorktreeError("目录不能包含 Git 或 Zhisway 管理文件。")
    source = local_path(tree.source, key)
    target = local_path(tree.path, key)
    if not source.is_dir():
        return
    if target.exists():
        raise WorktreeError("目标目录已存在。")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(source, target_is_directory=True)
    tree.prepared[key] = proof(tree.path, key)


async def _ignored(tree: Worktree, git: Git) -> None:
    manifest = local_path(tree.source, ".worktreeinclude")
    if not manifest.is_file():
        return
    patterns = []
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        try:
            patterns.append(relative(line))
        except WorktreeError:
            tree.warnings.append("忽略文件清单含越界或无效模式。")
    if not patterns:
        return
    paths = await git(
        tree.source,
        "ls-files",
        "-z",
        "--others",
        "--ignored",
        "--exclude-standard",
        "--",
        ".",
        ":(exclude,icase).zhisway",
        ":(exclude,icase).git",
    )
    for key in paths.split("\0"):
        if not key or not any(matches(relative(key), pattern) for pattern in patterns):
            continue
        try:
            await _copy(tree, key)
        except (OSError, WorktreeError) as error:
            tree.warnings.append(f"准备忽略文件 {key} 失败。{error}")


async def prepare_tree(tree: Worktree, config: WorktreeConfig, git: Git) -> None:
    steps = [("本地权限配置", _settings(tree, git))]
    if config.configure_git_hooks:
        steps.append(("Git Hook", _hooks(tree, git)))
    steps.extend((key, _link(tree, key)) for key in config.symlink_directories)
    if config.copy_ignored:
        steps.append(("忽略文件", _ignored(tree, git)))
    for name, step in steps:
        try:
            await step
        except (OSError, UnicodeError, SettingsError, WorktreeError) as error:
            tree.warnings.append(f"准备 {name} 失败。{error}")


class PreparedRemoval:
    def __init__(self, tree: Worktree) -> None:
        self.tree = tree
        self.directory: Path | None = None
        self.moved: list[tuple[str, Path]] = []

    def stage(self) -> None:
        if not self.tree.prepared:
            return
        self.directory = Path(
            mkdtemp(prefix=f".remove-{self.tree.id}-", dir=self.tree.path.parent)
        )
        for number, (key, expected) in enumerate(self.tree.prepared.items()):
            source = local_path(self.tree.path, key, leaf_link=True)
            if proof(self.tree.path, key) != expected:
                raise WorktreeError("准备产物在删除前发生变更。")
            backup = self.directory / str(number)
            source.rename(backup)
            self.moved.append((key, backup))
            if proof(self.directory, backup.name) != expected:
                raise WorktreeError("准备产物在移动时发生变更。")

    def finish(self, *, restore: bool) -> str:
        if self.directory is None:
            return ""
        errors = []
        for key, backup in reversed(self.moved):
            try:
                if restore:
                    target = local_path(self.tree.path, key, leaf_link=True)
                    if target.exists() or target.is_symlink():
                        raise WorktreeError("目标已有新文件")
                    backup.rename(target)
                else:
                    backup.unlink(missing_ok=True)
            except (OSError, WorktreeError):
                errors.append(key)
        if not errors:
            try:
                self.directory.rmdir()
                return ""
            except OSError:
                pass
        return f"准备产物仍保存在 {self.directory}。"
