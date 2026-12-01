import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml

from .settings import SettingsError, load_settings


def store_allow(
    path: Path, rule: str, check_settings: Callable[[dict], None] | None = None
) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _locked(path.with_suffix(path.suffix + ".lock")):
        return _update_allow(path, rule, check_settings)


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    if path.is_symlink():
        raise SettingsError("权限锁需要使用普通文件")
    with path.open("a+b") as file:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(file.fileno(), fcntl.LOCK_EX)
        # Closing the lock file releases the OS lock on either platform.
        yield


def _update_allow(
    path: Path, rule: str, check_settings: Callable[[dict], None] | None
) -> dict:
    data = load_settings(path)
    if check_settings is not None:
        check_settings(data)
    permissions = data.setdefault("permissions", {})
    choices = permissions.setdefault("allow", [])
    if not isinstance(choices, list):
        raise SettingsError("permissions.allow 必须是列表")
    if rule in choices:
        return data
    choices.append(rule)
    temporary = None
    try:
        with NamedTemporaryFile(
            dir=path.parent, encoding="utf-8", mode="w", delete=False
        ) as file:
            temporary = Path(file.name)
            yaml.safe_dump(data, file, allow_unicode=True, sort_keys=False)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return data
