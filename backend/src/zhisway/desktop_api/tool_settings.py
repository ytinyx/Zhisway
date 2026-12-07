import json
from dataclasses import dataclass
from pathlib import Path

from ..storage import atomic_write_text, try_file_lock
from ..tool import new_default_registry


@dataclass
class ToolSettingsError(Exception):
    status: int
    code: str
    message: str


class ToolSettings:
    def __init__(self, profile_dir: Path | None = None) -> None:
        self._path = profile_dir / "tool-settings.json" if profile_dir else None
        self._disabled: frozenset[str] = frozenset()
        registry = new_default_registry(Path.cwd())
        self._tools = {
            name: tool
            for name in sorted(registry.names())
            if (tool := registry.get(name)) is not None
        }

    def disabled(self) -> frozenset[str]:
        if self._path is None:
            return self._disabled
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            values = data["disabled"]
            if not isinstance(values, list) or any(
                not isinstance(value, str) or value not in self._tools
                for value in values
            ):
                raise ValueError("Invalid disabled tools")
            return frozenset(values)
        except FileNotFoundError:
            return frozenset()
        except (KeyError, OSError, RecursionError, TypeError, ValueError):
            raise ToolSettingsError(
                503, "tool_settings_storage", "无法读取本机工具设置。"
            ) from None

    def list(self) -> list[dict[str, str | bool]]:
        return self._rows(self.disabled())

    def set_enabled(self, name: str, enabled: bool) -> list[dict[str, str | bool]]:
        if name not in self._tools:
            raise ToolSettingsError(404, "tool_missing", "未找到此内置工具。")

        if self._path is None:
            self._disabled = self._updated(self._disabled, name, enabled)
            return self._rows(self._disabled)

        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            lock = try_file_lock(self._path.with_suffix(".lock"))
            if lock is None:
                raise ToolSettingsError(
                    409, "tool_settings_busy", "工具设置正在保存，请重试。"
                )
            try:
                current = self.disabled()
                updated = self._updated(current, name, enabled)
                if updated != current:
                    atomic_write_text(
                        self._path, json.dumps({"disabled": sorted(updated)})
                    )
            finally:
                lock.close()
        except OSError:
            raise ToolSettingsError(
                503, "tool_settings_storage", "无法保存本机工具设置。"
            ) from None
        return self._rows(updated)

    def _rows(self, disabled: frozenset[str]) -> list[dict[str, str | bool]]:
        return [
            {
                "name": name,
                "description": tool.description(),
                "category": tool.category,
                "enabled": name not in disabled,
            }
            for name, tool in self._tools.items()
        ]

    @staticmethod
    def _updated(disabled: frozenset[str], name: str, enabled: bool) -> frozenset[str]:
        return disabled - {name} if enabled else disabled | {name}
