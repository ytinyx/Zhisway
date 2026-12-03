import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from ..permission import parse_mode
from ..skills.parser import frontmatter


@dataclass(frozen=True, slots=True)
class Role:
    name: str
    description: str
    body: str
    source: str
    path: Path | None = None
    fingerprint: str = ""
    tools: frozenset[str] = frozenset()
    excluded: frozenset[str] = frozenset()
    model: str = "inherit"
    max_turns: int = 25
    permission_mode: str = "default"
    background: bool = False
    isolation: str = ""
    plan_mode_required: bool = False


def parse_role(
    data: bytes,
    source: str,
    model_names: frozenset[str],
    path: Path | None = None,
) -> tuple[Role, tuple[str, ...]]:
    meta, body = frontmatter(data.decode("utf-8"))
    name = meta.get("name")
    description = meta.get("description")
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,32}", name):
        raise ValueError("角色名称需要 1–32 个英文字母、数字或连字符")
    if not isinstance(description, str) or not description.strip() or not body:
        raise ValueError("角色需要 description 和指令正文")
    tools = _tools(meta, "tools")
    excluded = _tools(meta, "disallowedTools")
    max_turns, background = meta.get("maxTurns", 25), meta.get("background", False)
    if type(max_turns) is not int or max_turns < 1:
        raise ValueError("maxTurns 需要是正整数")
    if type(background) is not bool:
        raise ValueError("background 需要是布尔值")
    plan = meta.get("plan_mode_required", False)
    if type(plan) is not bool:
        raise ValueError("plan_mode_required 需要是布尔值")
    isolation = meta.get("isolation", "")
    if not isinstance(isolation, str) or isolation not in ("", "worktree"):
        raise ValueError("isolation 需要为空或 worktree")
    diagnostics = []
    mode = meta.get("permissionMode", "default")
    if isinstance(mode, str):
        if mode.casefold() == "dontask":
            valid = source == "user"
            mode = "dontAsk"
        else:
            parsed, valid = parse_mode(mode)
            mode = str(parsed)
    else:
        valid = False
    if not valid:
        mode = "default"
        diagnostics.append("permissionMode 不可用，使用 default")
    model = meta.get("model", "inherit")
    if not isinstance(model, str) or (model != "inherit" and model not in model_names):
        if not (source == "builtin" and model == "haiku"):
            diagnostics.append("角色模型不可用，使用 inherit")
        model = "inherit"
    return (
        Role(
            name.casefold(),
            description.strip(),
            body,
            source,
            path,
            hashlib.sha256(data).hexdigest(),
            tools,
            excluded,
            model,
            max_turns,
            mode,
            background,
            isolation,
            plan,
        ),
        tuple(diagnostics),
    )


def _tools(meta: dict, key: str) -> frozenset[str]:
    values = meta.get(key, [])
    if not isinstance(values, list) or any(
        not isinstance(item, str) or not item.strip() for item in values
    ):
        raise ValueError(f"{key} 需要是非空工具名的列表")
    return frozenset(values)
