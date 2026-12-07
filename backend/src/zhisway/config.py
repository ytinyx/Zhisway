from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast
from urllib.parse import urlsplit

import httpx
import yaml

ProtocolName = Literal["anthropic", "openai"]
ReasoningEffort = Literal[
    "off", "on", "none", "minimal", "low", "medium", "high", "xhigh", "max"
]
ReasoningFormat = Literal["openai", "deepseek", "mimo", "anthropic"]
DEFAULT_ANTHROPIC_CONTEXT_WINDOW = 200_000
DEFAULT_OPENAI_CONTEXT_WINDOW = 128_000


@dataclass
class ProviderConfig:
    name: str
    protocol: ProtocolName
    api_key: str = field(repr=False)
    model: str
    base_url: str | None = None
    thinking: bool = False
    context_window: int = 0
    reasoning_effort: ReasoningEffort | None = None
    reasoning_format: ReasoningFormat = "openai"


def effective_context_window(provider: ProviderConfig) -> int:
    if provider.context_window > 0:
        return provider.context_window
    if provider.protocol == "openai":
        return DEFAULT_OPENAI_CONTEXT_WINDOW
    return DEFAULT_ANTHROPIC_CONTEXT_WINDOW


@dataclass(frozen=True, slots=True)
class WorktreeConfig:
    symlink_directories: tuple[str, ...] = ()
    copy_ignored: bool = False
    configure_git_hooks: bool = False


@dataclass(frozen=True, slots=True)
class TeamConfig:
    coordinator_mode: bool = False
    fork_teammate: bool = False


@dataclass
class Config:
    providers: list[ProviderConfig]
    enable_subagent_background: bool = True
    worktree: WorktreeConfig = field(default_factory=WorktreeConfig)
    teams: TeamConfig = field(default_factory=TeamConfig)


class ConfigError(Exception):
    """Raised for an unreadable or invalid startup configuration."""


class MissingConfigError(ConfigError):
    """Raised when the requested configuration file does not exist."""


def load(path: str | Path) -> Config:
    path = Path(path)
    try:
        source = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise MissingConfigError(f"配置文件不存在 {path}") from None
    except (OSError, UnicodeError):
        raise ConfigError(f"无法读取配置文件 {path}，请检查权限和 UTF-8 编码") from None

    try:
        data = yaml.safe_load(source)
    except (yaml.YAMLError, ValueError, AttributeError) as error:
        # PyYAML scalar constructors can fail before attaching a source location.
        mark = getattr(error, "problem_mark", None)
        line = f"第 {mark.line + 1} 行 " if mark is not None else ""
        raise ConfigError(f"配置文件 {path} 的{line}YAML 格式或值有误") from None

    return _from_dict(data)


def _from_dict(data: object) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("配置必须是包含 providers 的 YAML 对象")
    providers = data.get("providers")
    if not isinstance(providers, list) or not providers:
        raise ConfigError("providers 必须是非空列表")
    background = data.get("enable_subagent_background", True)
    if type(background) is not bool:
        raise ConfigError("enable_subagent_background 必须是布尔值")
    return Config(
        [_parse_provider(item, index) for index, item in enumerate(providers)],
        background,
        _worktree(data.get("worktree", {})),
        _teams(data.get("features", {})),
    )


def _teams(data: object) -> TeamConfig:
    if not isinstance(data, dict):
        raise ConfigError("features 必须是一个配置对象")
    coordinator = data.get("coordinator_mode", False)
    fork = data.get("fork_teammate", False)
    if type(coordinator) is not bool or type(fork) is not bool:
        raise ConfigError("features 的团队开关必须是布尔值")
    return TeamConfig(coordinator, fork)


def _worktree(data: object) -> WorktreeConfig:
    if not isinstance(data, dict):
        raise ConfigError("worktree 必须是一个配置对象")
    directories = data.get("symlink_directories", [])
    copy_ignored = data.get("copy_ignored", False)
    configure_hooks = data.get("configure_git_hooks", False)
    if not isinstance(directories, list) or not all(
        isinstance(item, str) for item in directories
    ):
        raise ConfigError("worktree.symlink_directories 必须是路径列表")
    if type(copy_ignored) is not bool or type(configure_hooks) is not bool:
        raise ConfigError("worktree 的开关必须是布尔值")
    return WorktreeConfig(tuple(directories), copy_ignored, configure_hooks)


def _parse_provider(item: object, index: int) -> ProviderConfig:
    location = f"providers[{index}]"
    if not isinstance(item, dict):
        raise ConfigError(f"{location} 必须是一个配置对象")

    name = _required_text(item, "name", location)
    protocol = _required_text(item, "protocol", location)
    api_key = _required_text(item, "api_key", location)
    model = _required_text(item, "model", location)
    if protocol not in ("anthropic", "openai"):
        raise ConfigError(f"{location}.protocol 只能为 anthropic 或 openai")

    base_url = _base_url(item.get("base_url"), location)

    thinking = item.get("thinking", False)
    if not isinstance(thinking, bool):
        raise ConfigError(f"{location}.thinking 必须为布尔值 true 或 false")

    context_window = item.get("context_window", 0)
    if type(context_window) is not int or context_window < 0:
        raise ConfigError(f"{location}.context_window 必须是非负整数（单位 Token）")

    return ProviderConfig(
        name=name,
        protocol=cast(ProtocolName, protocol),
        api_key=api_key,
        model=model,
        base_url=base_url,
        thinking=thinking,
        context_window=context_window,
    )


def _base_url(value: object, location: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{location}.base_url 必须是字符串")
    value = value.strip()
    if not value:
        return None
    try:
        url = httpx.URL(value)
        # The Chat Completions adapter also parses the original authority.
        hostname = urlsplit(value).hostname
        if (
            hostname
            and url.is_absolute_url
            and url.scheme in ("http", "https")
            and (url.port is None or 0 <= url.port <= 65535)
        ):
            # Both SDKs append the request endpoint to the raw path.
            if b"?" in url.raw_path:
                raise ConfigError(f"{location}.base_url 须省略 URL 查询串")
            return value
    except (httpx.InvalidURL, ValueError):
        pass
    raise ConfigError(f"{location}.base_url 必须是包含主机的 HTTP 或 HTTPS 绝对地址")


def _required_text(item: dict, key: str, location: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{location}.{key} 必须是非空字符串")
    return value
