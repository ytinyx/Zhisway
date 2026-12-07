import hashlib
import math
import re
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .conditions import Condition, parse_condition
from .events import Event, selectable
from .models import Action, HookConfig, HookRule

_MAX_CONFIG = 128 * 1024
_NAME = re.compile(r"\w[\w.-]{0,63}")
_HEADERS = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def read_config_bytes(path: Path) -> bytes:
    if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("需要可读取的普通配置文件")
    with path.open("rb") as file:
        content = file.read(_MAX_CONFIG + 1)
    if len(content) > _MAX_CONFIG:
        raise ValueError("钩子配置超过大小上限")
    return content


def fingerprint(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load_hooks(root: Path, *, home: Path | None = None) -> HookConfig:
    root = root.resolve()
    home = (home or Path.home()).resolve()
    project_path = root / ".zhisway/hooks.yaml"
    paths = (home / ".zhisway/hooks.yaml", project_path)
    rules = {}
    sources = []
    digest = None
    for project, path in zip((False, True), paths, strict=True):
        if path in sources:
            continue
        try:
            data = read_config_bytes(path)
            payload = yaml.safe_load(data.decode("utf-8-sig"))
            if not isinstance(payload, dict) or not isinstance(
                rows := payload.get("hooks"), list
            ):
                raise TypeError("顶层须包含 hooks 列表")
        except FileNotFoundError:
            continue
        except (
            OSError,
            UnicodeError,
            yaml.YAMLError,
            TypeError,
            ValueError,
            RuntimeError,
        ):
            print(f"{path}：无法读取有效的钩子配置。", file=sys.stderr)
            continue
        sources.append(path)
        if project:
            digest = fingerprint(data)
        for index, raw in enumerate(rows, 1):
            try:
                rule = _read_rule(raw, project)
                if rule.name in rules:
                    raise ValueError("钩子同名冲突")
            except (TypeError, ValueError, RecursionError) as error:
                name = raw.get("name") if isinstance(raw, dict) else None
                label = (
                    name
                    if isinstance(name, str) and _NAME.fullmatch(name)
                    else f"第 {index} 项"
                )
                print(f"{path}：钩子 {label} 已跳过（{error}）。", file=sys.stderr)
                continue
            rules[rule.name] = rule
    return HookConfig(root, project_path, digest, tuple(sources), tuple(rules.values()))


def _read_rule(raw: object, project: bool) -> HookRule:
    if not isinstance(raw, dict) or (
        set(raw) - {"name", "event", "if", "action", "only_once", "async", "timeout"}
    ):
        raise ValueError("规则字段无效")
    name = _required(raw, "name")
    if not _NAME.fullmatch(name):
        raise ValueError("规则名无效")
    event_name = _required(raw, "event")
    try:
        event = Event(event_name)
    except ValueError:
        raise ValueError("未知钩子事件") from None
    once, background = raw.get("only_once", False), raw.get("async", False)
    if not isinstance(once, bool) or not isinstance(background, bool):
        raise TypeError("only_once 和 async 需要布尔值")
    if background and event.blocking:
        raise ValueError("拦截事件不能异步")
    value = raw.get("timeout", "30s")
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?s", value):
        raise ValueError("timeout 需要以 s 表示正数秒")
    timeout = float(value[:-1])
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout 需要以 s 表示正数秒")
    predicate = parse_condition(raw["if"]) if "if" in raw else Condition()
    return HookRule(
        name,
        event,
        _action(raw.get("action")),
        predicate,
        project,
        once,
        background,
        timeout,
    )


def _required(row: dict, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"缺少有效字段 {key}")
    return value


def _action(raw: object) -> Action:
    if not isinstance(raw, dict):
        raise TypeError("action 需要为对象")
    kind = raw.get("type")
    if kind == "shell":
        return Action("shell", command=_required(raw, "command"))
    if kind == "prompt":
        return Action("prompt", text=_required(raw, "text"))
    if kind == "subagent":
        return Action(
            "subagent",
            text=_required(raw, "prompt"),
            agent_name=_required(raw, "agent_name"),
        )
    if kind != "http":
        raise ValueError("未知动作类型")
    url = _required(raw, "url")
    method = raw.get("method", "POST")
    headers = raw.get("headers", {})
    body = raw.get("body")
    fields = raw.get("include_fields", [])
    validate_http_url(url)
    if (
        not isinstance(method, str)
        or not re.fullmatch("[A-Za-z]{1,12}", method)
        or not isinstance(headers, dict)
        or not all(
            isinstance(key, str)
            and _HEADERS.fullmatch(key)
            and key.casefold() not in {"host", "content-length", "transfer-encoding"}
            and isinstance(value, str)
            and not any(char in value for char in "\r\n\0")
            for key, value in headers.items()
        )
        or (body is not None and not isinstance(body, str))
        or not isinstance(fields, list)
        or len(fields) > 64
        or any(not isinstance(key, str) or not selectable(key) for key in fields)
    ):
        raise ValueError("HTTP 动作字段无效")
    return Action(
        "http",
        url=url,
        method=method.upper(),
        headers=tuple(headers.items()),
        body=body,
        include_fields=tuple(fields),
    )


def validate_http_url(address: str) -> None:
    try:
        url = urlsplit(address)
        port = url.port
    except ValueError:
        raise ValueError("HTTP 目标地址无效") from None
    if (
        not url.hostname
        or url.username is not None
        or url.password is not None
        or url.fragment
        or port == 0
        or any(char.isspace() or char == "\\" for char in address)
        or (
            url.scheme != "https"
            and not (
                url.scheme == "http"
                and url.hostname in {"127.0.0.1", "::1", "localhost"}
            )
        )
    ):
        raise ValueError("HTTP 动作需要无内嵌凭据的 HTTPS 或回环 HTTP 地址")
