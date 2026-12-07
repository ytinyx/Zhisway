import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml

_VALID_NAME = re.compile(r"[A-Za-z0-9_-]+")
_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


@dataclass
class ServerConfig:
    type: Literal["stdio", "http"]
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict, repr=False)
    url: str = field(default="", repr=False)
    headers: dict[str, str] = field(default_factory=dict, repr=False)
    secrets: tuple[str, ...] = field(default_factory=tuple, repr=False)


@dataclass
class Config:
    servers: dict[str, ServerConfig] = field(default_factory=dict)


def warn(message: str) -> None:
    print(f"[mcp] {message}", file=sys.stderr)


def _read_layer(path: Path, label: str) -> dict:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, yaml.YAMLError):
        warn(f"跳过无法读取的 {label} MCP 配置")
        return {}
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not isinstance(raw.get("mcp_servers", {}), dict):
        warn(f"跳过格式无效的 {label} MCP 配置")
        return {}
    return raw.get("mcp_servers", {})


def _url_ok(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return parsed.scheme in ("http", "https") and bool(parsed.hostname)
    except ValueError:
        return False


def parse_server(
    name: str, entry: Any, *, warn_missing_variables: bool = True
) -> ServerConfig | None:
    if not isinstance(entry, dict):
        return None
    kind = entry.get("type")
    command = entry.get("command", "")
    args = entry.get("args", [])
    url = entry.get("url", "")
    if (
        kind not in ("stdio", "http")
        or not isinstance(command, str)
        or not isinstance(url, str)
    ):
        return None
    if kind == "stdio" and not command.strip() or kind == "http" and not _url_ok(url):
        return None
    if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
        return None
    missing: set[str] = set()
    secrets: set[str] = set()

    def expand(match: re.Match[str]) -> str:
        key = match[1]
        if value := os.environ.get(key):
            secrets.add(value)
            return value
        if key not in os.environ:
            missing.add(key)
        return ""

    tables = {}
    for field_name in ("env", "headers"):
        source = entry.get(field_name, {})
        if not isinstance(source, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in source.items()
        ):
            return None
        tables[field_name] = {
            key: _VARIABLE.sub(expand, value) for key, value in source.items()
        }

    if warn_missing_variables:
        for key in sorted(missing):
            warn(f"{name} 引用了未定义的环境变量 {key}")
    return ServerConfig(
        kind,
        command,
        list(args),
        tables["env"],
        url,
        tables["headers"],
        tuple(sorted(secrets)),
    )


def load_config_layers(
    root: Path, *, user_home: Path | None = None
) -> tuple[dict, dict]:
    if user_home is None:
        try:
            user_home = Path.home()
        except RuntimeError:
            pass
    user = (
        _read_layer(user_home / ".zhisway/config.yaml", "用户级") if user_home else {}
    )
    project = _read_layer(root / ".zhisway.yaml", "项目级")
    return user, project


def valid_server_name(name: object) -> bool:
    return isinstance(name, str) and _VALID_NAME.fullmatch(name) is not None


def load_config(root: Path, *, user_home: Path | None = None) -> Config:
    user, project = load_config_layers(root, user_home=user_home)
    servers = {}
    for name, entry in (user | project).items():
        if not valid_server_name(name):
            warn("跳过名称无效的 MCP 服务")
        elif (config := parse_server(name, entry)) is not None:
            servers[name] = config
        else:
            warn(f"跳过字段无效的 MCP 服务 {name}")
    return Config(servers)
