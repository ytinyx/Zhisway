from pathlib import Path

_LOCAL_SETTINGS = {
    ".zhisway/settings.yaml",
    ".zhisway/settings.local.yaml",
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


def is_protected_setting(target: str) -> bool:
    return target.casefold() in _LOCAL_SETTINGS


def search_pattern_is_relative(pattern: str) -> bool:
    mask = Path(pattern)
    return not mask.anchor and ".." not in mask.parts
