import sys
from pathlib import Path
from typing import Any

import yaml

from ..llm import ToolCall
from ..tool import parse_arguments
from ..tool.team_tools import NAMES as TEAM_TOOLS
from . import Category
from .rule import RuleSet, parse_rule

_NAMES = {
    "read_file": "Read",
    "write_file": "Write",
    "edit_file": "Edit",
    "glob": "Glob",
    "grep": "Grep",
    "bash": "Bash",
    "tool_search": "ToolSearch",
}
FILE_TOOLS = frozenset({"read_file", "write_file", "edit_file", "glob", "grep"})


class SettingsError(ValueError):
    pass


def load_settings(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        raise SettingsError("无法读取权限配置") from error
    if data is None:
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("permissions", {}), dict):
        raise SettingsError("权限配置应为 YAML 对象")
    return data


def to_rule_set(settings: dict[str, Any], source: Path | None = None) -> RuleSet:
    rules = RuleSet()
    policy = settings.get("permissions", {})
    typed = policy.get("match_syntax") == "typed"
    for key, destination in (
        ("allow", rules.allow),
        ("deny", rules.deny),
        ("ask", rules.ask),
    ):
        names = policy.get(key, [])
        if isinstance(names, list):
            for index, raw in enumerate(names, 1):
                try:
                    rule = (
                        parse_rule(raw, key == "allow", typed=typed)
                        if isinstance(raw, str)
                        else None
                    )
                except ValueError:
                    rule = None
                if rule is None:
                    print(
                        f"权限配置 {source or '本机规则'} 的 {key} 第 {index} 条规则无效，已跳过。",
                        file=sys.stderr,
                    )
                else:
                    destination.append(rule)
    return rules


def friendly_name(internal: str) -> str:
    return _NAMES.get(internal, internal)


def categorize(internal: str, read_only: bool) -> Category:
    if read_only or internal in ("read_file", "glob", "grep"):
        return Category.READ
    if internal in ("write_file", "edit_file"):
        return Category.WRITE
    return Category.EXEC


def extract_target(
    call: ToolCall, *, mcp_server: str | None = None
) -> tuple[str, bool, bool]:
    is_file = call.name in FILE_TOOLS
    try:
        values = parse_arguments(call.input)
    except (TypeError, ValueError):
        return "", is_file, False
    if is_file:
        value = values.get("path", "." if call.name in ("glob", "grep") else None)
        if isinstance(value, str) and (value or call.name in ("glob", "grep")):
            return value or ".", True, True
    elif call.name == "bash":
        value = values.get("command")
        if isinstance(value, str) and value.strip():
            return value, False, True
    elif call.name == "tool_search":
        value = values.get("query")
        if isinstance(value, str) and value.strip():
            return "", False, True
    elif call.name in TEAM_TOOLS:
        return "", False, True
    elif call.name in {"agent", "task_list", "task_get", "task_stop", "send_message"}:
        if call.name == "task_list":
            return "", False, True
        if call.name == "agent":
            role = values.get("subagent_type", "")
            if isinstance(role, str):
                return role.strip().casefold() or "fork", False, True
        else:
            key = "name" if call.name == "send_message" else "task_id"
            target = values.get(key)
            if isinstance(target, str) and target.strip():
                return target.strip().casefold(), False, True
    elif (
        (mcp_server is not None and call.name.startswith(f"mcp__{mcp_server}__"))
        or call.name.startswith("skill__")
        or call.name == "install_skill"
    ):
        return "", False, True
    return "", is_file, False
