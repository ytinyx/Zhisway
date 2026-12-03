import os
from pathlib import Path

from ..permission.persist import update_settings
from ..permission.settings import load_settings
from .loader import fingerprint, read_config_bytes
from .models import HookConfig


class HookTrust:
    def __init__(self, home: Path | None = None) -> None:
        self.path = (home or Path.home()).resolve() / ".zhisway/hook-trust.yaml"

    @staticmethod
    def current(config: HookConfig) -> bool:
        if config.fingerprint is None:
            return False
        try:
            return (
                fingerprint(read_config_bytes(config.project_path))
                == config.fingerprint
            )
        except (OSError, ValueError, RuntimeError):
            return False

    def authorized(self, config: HookConfig) -> bool:
        if not self.current(config):
            return False
        try:
            if self.path.resolve() != self.path:
                return False
            records = load_settings(self.path).get("workspaces", {})
            return (
                isinstance(records, dict)
                and records.get(os.path.normcase(str(config.root)))
                == config.fingerprint
            )
        except (OSError, RuntimeError, ValueError):
            return False

    def grant(self, config: HookConfig) -> None:
        self._change(config, True)

    def revoke(self, config: HookConfig) -> None:
        self._change(config, False)

    def _change(self, config: HookConfig, grant: bool) -> None:
        if self.path.resolve() != self.path:
            raise ValueError("本机钩子授权文件的路径已重定向")

        def update(data: dict) -> bool:
            records = data.setdefault("workspaces", {})
            if not isinstance(records, dict):
                raise TypeError("本机钩子授权文件格式无效")
            key = os.path.normcase(str(config.root))
            if grant:
                if not self.current(config):
                    raise ValueError("项目钩子配置已修改，请重启后确认")
                records[key] = config.fingerprint
                return True
            return records.pop(key, None) is not None

        update_settings(self.path, update)
