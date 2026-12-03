from collections.abc import Iterator
from pathlib import Path

_LOCAL_SETTINGS = {
    ".zhisway/settings.yaml",
    ".zhisway/settings.local.yaml",
    ".zhisway/settings.local.yaml.lock",
    ".zhisway/config.yaml",
    ".zhisway/hooks.yaml",
    ".zhisway/hook-trust.yaml",
    ".zhisway/hook-trust.yaml.lock",
    ".zhisway.yaml",
}


def resolve_root(root: Path) -> Path:
    resolved = root.expanduser().resolve(strict=True)
    if not resolved.is_dir():
        raise NotADirectoryError
    return resolved


def project_target(root: Path | None, path: str) -> str | None:
    if root is None:
        return None
    try:
        resolved = (root / path).resolve()
        return resolved.relative_to(root).as_posix()
    except (OSError, RuntimeError, ValueError):
        return None


def is_protected_setting(root: Path | None, target: str) -> bool:
    normalized = target.replace("\\", "/").casefold()
    if normalized in _LOCAL_SETTINGS or normalized.startswith(".zhisway/agents/"):
        return True
    if root is not None:
        agents = Path.home().resolve() / ".zhisway" / "agents"
        if agents.is_relative_to(root) and (root / target).is_relative_to(agents):
            return True
    return any(
        resolved.casefold() == target.casefold()
        for entry in protected_setting_paths(root)
        if (resolved := project_target(root, entry)) is not None
    )


def protected_setting_paths(root: Path | None) -> Iterator[Path]:
    if root is None:
        return
    yield from (root / entry for entry in _LOCAL_SETTINGS)
    home = Path.home().resolve()
    for entry in (
        ".zhisway/hooks.yaml",
        ".zhisway/hook-trust.yaml",
        ".zhisway/hook-trust.yaml.lock",
    ):
        path = home / entry
        if path.is_relative_to(root):
            yield path


def search_pattern_is_relative(pattern: str) -> bool:
    mask = Path(pattern)
    return not mask.anchor and ".." not in mask.parts
