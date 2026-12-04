from dataclasses import dataclass
from pathlib import Path

from ..config import Config, ConfigError, MissingConfigError, ProviderConfig, load
from ..hooks.engine import HookEngine
from ..instructions import load_instructions
from ..memory import MemoryManager
from ..permission.engine import new_engine
from ..tool import Registry, new_default_registry
from ..worktree.manager import Manager, git
from ..worktree.models import WorktreeError
from ..worktree.setup import LOCAL_SETTINGS


def launch_paths(directory: Path) -> tuple[Path, Path | None]:
    for parent in directory.parents:
        if parent.name == "worktrees" and parent.parent.name == ".zhisway":
            root = parent.parent.parent
            if (root / ".git").exists():
                return root, directory
    return directory, None


def workspace_resources(root: Path, providers: list[ProviderConfig]):
    secrets = tuple(provider.api_key for provider in providers)
    return (
        new_engine(root),
        load_instructions(root),
        MemoryManager(root, secrets=secrets),
        HookEngine.load(root, secrets=secrets),
    )


async def worktree_permission(parent, root: Path, source: Path):
    base = parent or new_engine(source)
    tracked = await git(root, "ls-files", "--", LOCAL_SETTINGS)
    return base.in_checkout(root, local_enabled=not tracked)


@dataclass
class Workspace:
    root: Path
    path: Path
    config: Config | None
    config_error: str
    binding: str | None

    @classmethod
    def open(cls, directory: Path) -> "Workspace":
        if not directory.is_absolute() or not directory.is_dir():
            raise ValueError("请选择存在的本机目录。")
        directory = directory.resolve(strict=True)
        root, tree_path = launch_paths(directory)
        try:
            config = load(root / ".zhisway" / "config.yaml")
            error = ""
        except MissingConfigError:
            config, error = None, ""
        except ConfigError as exc:
            config, error = None, str(exc)
        return cls(
            root, directory, config, error, str(tree_path) if tree_path else None
        )

    @property
    def providers(self) -> list[ProviderConfig]:
        return self.config.providers if self.config else []

    @property
    def registry(self) -> Registry:
        return new_default_registry(self.root)

    async def manager(self) -> Manager:
        return await Manager.open(
            self.root, self.config.worktree if self.config else None
        )

    async def validate_binding(self) -> None:
        if self.binding is None:
            return
        manager = await self.manager()
        try:
            tree = self.selected_tree(manager)
            self.binding = str(tree.path)
        finally:
            await manager.close()

    def selected_tree(self, manager: Manager):
        matches = [
            tree for tree in manager.list() if self.path.is_relative_to(tree.path)
        ]
        if len(matches) != 1:
            raise WorktreeError("所选目录没有唯一匹配的已登记工作树。")
        return matches[0]
