from pathlib import Path
from typing import Any

import yaml

from ..llm import ToolCall
from ..tool import parse_arguments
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


def to_rule_set(settings: dict[str, Any]) -> RuleSet:
    rules = RuleSet()
    for key, destination in (
        ("allow", rules.allow),
        ("deny", rules.deny),
        ("ask", rules.ask),
    ):
        names = settings.get("permissions", {}).get(key, [])
        if isinstance(names, list):
            destination.extend(
                item
                for raw in names
                if isinstance(raw, str)
                and (item := parse_rule(raw, key == "allow")) is not None
            )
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
    elif (
        (mcp_server is not None and call.name.startswith(f"mcp__{mcp_server}__"))
        or call.name.startswith("skill__")
        or call.name == "install_skill"
    ):
        return "", False, True
    return "", is_file, False
