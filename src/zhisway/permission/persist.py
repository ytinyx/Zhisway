import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml

from .settings import SettingsError, load_settings


def store_allow(path: Path, rule: str) -> dict:
    data = load_settings(path)
    permissions = data.setdefault("permissions", {})
    choices = permissions.setdefault("allow", [])
    if not isinstance(choices, list):
        raise SettingsError("permissions.allow 必须是列表")
    if rule in choices:
        return data
    choices.append(rule)
    path.parent.mkdir(parents=True, exist_ok=True)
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
