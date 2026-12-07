"""Manage MCP connections and workspace-specific desktop authorization."""

import json
import os
import re
from dataclasses import asdict, dataclass
from hashlib import sha256
from hmac import compare_digest, digest
from pathlib import Path, PureWindowsPath
from secrets import token_bytes
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..mcp.config import (
    Config,
    ServerConfig,
    load_config_layers,
    parse_server,
    valid_server_name,
)

_PROFILE_SIZE = 2 * 1024 * 1024
_CONNECTION_FIELDS = ("type", "command", "args", "env", "url", "headers")
_REVISION_KEY = token_bytes(32)
_Source = Literal["desktop", "user", "project"]
_Argument = Annotated[str, Field(max_length=4096)]


class McpSettingsError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class McpServerInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9_-]+$")
    transport: Literal["stdio", "http"]
    command: str = Field(default="", max_length=4096, repr=False)
    args: list[_Argument] = Field(default_factory=list, max_length=64, repr=False)
    url: str = Field(default="", max_length=2048, repr=False)

    @model_validator(mode="after")
    def check_transport(self) -> Self:
        if not valid_server_name(self.name):
            raise ValueError("服务名称只能包含字母、数字、下划线和连字符。")
        if self.transport == "stdio":
            self.command = self.command.strip()
            if (
                not self.command
                or self.url
                or any(
                    character in value
                    for value in (self.command, *self.args)
                    for character in "\0\r\n"
                )
            ):
                raise ValueError("请提供启动命令，并逐个填写其参数。")
        else:
            self.url = self.url.strip()
            if self.command or self.args or not _valid_http_url(self.url):
                raise ValueError("请填写不包含凭据、查询参数或片段的 HTTP 地址。")
        return self

    def connection(self) -> dict[str, Any]:
        if self.transport == "http":
            return {"type": "http", "url": self.url}
        return {"type": "stdio", "command": self.command, "args": self.args}


def _valid_http_url(url: str) -> bool:
    if any(character.isspace() or ord(character) < 32 for character in url):
        return False
    if any(character in url for character in ("?", "#", "\\")):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
        return (
            parts.scheme in {"http", "https"}
            and bool(parts.hostname)
            and parts.username is None
            and (port is None or port > 0)
        )
    except ValueError:
        return False


class _Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    servers: dict[str, McpServerInput] = Field(default_factory=dict)
    approvals: dict[str, dict[str, str]] = Field(default_factory=dict)


@dataclass(frozen=True)
class _Entry:
    config: ServerConfig
    source: _Source
    fingerprint: str


def _digest(value: Any) -> str:
    serialized = json.dumps(value, sort_keys=True, ensure_ascii=True)
    return sha256(serialized.encode("utf-8")).hexdigest()


def _revision(workspace: str, name: str, fingerprint: str) -> str:
    data = f"{workspace}:{name}:{fingerprint}".encode("ascii")
    return digest(_REVISION_KEY, data, "sha256").hex()


def _target_hint(config: ServerConfig) -> str:
    if config.type == "http":
        hint = urlsplit(config.url).hostname or ""
        safe = re.fullmatch(r"[A-Za-z0-9.:-]{1,253}", hint)
    else:
        hint = PureWindowsPath(config.command).name
        safe = re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", hint)
    confidential = (*config.secrets, *config.env.values(), *config.headers.values())
    if not safe or any(
        value and value.casefold() in hint.casefold() for value in confidential
    ):
        return ""
    return hint


class McpSettings:
    def __init__(
        self, profile_dir: Path | None, *, user_home: Path | None = None
    ) -> None:
        self.path = (
            profile_dir / "mcp-settings.json" if profile_dir is not None else None
        )
        self.user_home = user_home
        self._lock = Lock()
        self._profile = _Profile()
        self._read_failed = False
        if self.path is not None:
            try:
                with self.path.open("rb") as file:
                    content = file.read(_PROFILE_SIZE + 1)
                if len(content) > _PROFILE_SIZE:
                    raise ValueError("MCP profile is too large")
                data = _Profile.model_validate_json(content)
                if any(name != item.name for name, item in data.servers.items()):
                    raise ValueError("MCP profile contains an inconsistent server name")
                self._profile = data
            except FileNotFoundError:
                pass
            except (OSError, ValueError):
                self._read_failed = True

    def _ensure_available(self) -> None:
        if self._read_failed:
            raise McpSettingsError(
                500, "mcp_settings_read", "无法读取桌面的 MCP 设置。"
            )

    def _save(self, data: _Profile) -> None:
        if self.path is not None:
            serialized = data.model_dump_json().encode("utf-8")
            if len(serialized) > _PROFILE_SIZE:
                raise McpSettingsError(
                    409, "mcp_settings_full", "MCP 设置已达到保存上限。"
                )
            temp_path = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with NamedTemporaryFile(dir=self.path.parent, delete=False) as file:
                    temp_path = Path(file.name)
                    file.write(serialized)
                os.replace(temp_path, self.path)
            except OSError:
                raise McpSettingsError(
                    500, "mcp_settings_write", "无法保存桌面的 MCP 设置。"
                ) from None
            finally:
                if temp_path is not None:
                    try:
                        temp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
        self._profile = data

    def _entries(self, user: dict, project: dict) -> dict[str, _Entry]:
        raw: dict[str, tuple[object, _Source]] = {
            name: (entry.connection(), "desktop")
            for name, entry in self._profile.servers.items()
        }
        raw.update((name, (entry, "user")) for name, entry in user.items())
        raw.update((name, (entry, "project")) for name, entry in project.items())
        results = {}
        for name, (entry, source) in raw.items():
            if not valid_server_name(name) or not isinstance(entry, dict):
                continue
            config = parse_server(name, entry, warn_missing_variables=False)
            if config is not None:
                connection = {key: entry.get(key) for key in _CONNECTION_FIELDS}
                results[name] = _Entry(
                    config, source, _digest((source, connection, asdict(config)))
                )
        return results

    def _rows(self, key: str, entries: dict[str, _Entry]) -> list[dict]:
        approvals = self._profile.approvals.get(key, {})
        return [
            {
                "name": name,
                "transport": entry.config.type,
                "source": entry.source,
                "enabled": approvals.get(name) == entry.fingerprint,
                "revision": _revision(key, name, entry.fingerprint),
                "target": _target_hint(entry.config),
            }
            for name, entry in sorted(entries.items())
        ]

    def list(self, root: Path) -> list[dict]:
        with self._lock:
            self._ensure_available()
            layers = load_config_layers(root, user_home=self.user_home)
            return self._rows(_workspace_key(root), self._entries(*layers))

    def set_enabled(
        self, root: Path, name: str, enabled: bool, *, revision: str | None = None
    ) -> list[dict]:
        with self._lock:
            self._ensure_available()
            entries = self._entries(*load_config_layers(root, user_home=self.user_home))
            if name not in entries:
                raise McpSettingsError(
                    404, "mcp_server_missing", "MCP 服务已变化，请刷新列表。"
                )
            key = _workspace_key(root)
            fingerprint = entries[name].fingerprint
            if revision is not None and not compare_digest(
                revision.encode("utf-8"),
                _revision(key, name, fingerprint).encode("ascii"),
            ):
                raise McpSettingsError(
                    409,
                    "mcp_settings_changed",
                    "MCP 服务配置已变化，请刷新列表后重新确认。",
                )
            updated = self._profile.model_copy(deep=True)
            approvals = updated.approvals.setdefault(key, {})
            if enabled:
                approvals[name] = fingerprint
            else:
                approvals.pop(name, None)
                if not approvals:
                    del updated.approvals[key]
            self._save(updated)
            return self._rows(key, entries)

    def add(self, root: Path, item: McpServerInput) -> list[dict]:
        with self._lock:
            self._ensure_available()
            user, project = load_config_layers(root, user_home=self.user_home)
            if (
                item.name in self._profile.servers
                or item.name in user
                or item.name in project
            ):
                raise McpSettingsError(
                    409, "mcp_server_exists", "已有同名的 MCP 服务。"
                )
            updated = self._profile.model_copy(deep=True)
            updated.servers[item.name] = item.model_copy(deep=True)
            self._save(updated)
            return self._rows(_workspace_key(root), self._entries(user, project))

    def enabled_config(self, root: Path) -> Config:
        with self._lock:
            if self._read_failed:
                return Config()
            approvals = self._profile.approvals.get(_workspace_key(root), {})
            if not approvals:
                return Config()
            entries = self._entries(*load_config_layers(root, user_home=self.user_home))
            return Config(
                {
                    name: entry.config
                    for name, entry in entries.items()
                    if approvals.get(name) == entry.fingerprint
                }
            )


def _workspace_key(root: Path) -> str:
    return _digest(os.path.normcase(str(root.resolve())))
