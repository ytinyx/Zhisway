from __future__ import annotations

import hashlib
import json
import re
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import yaml

MAX_MANIFEST = 64 * 1024
MAX_SCRIPT = 8 * 1024 * 1024


class SkillError(ValueError):
    """A user-displayable skill definition or execution error."""


def _name(text: object) -> bool:
    return (
        isinstance(text, str) and re.fullmatch("[a-z][a-z0-9-]{0,31}", text) is not None
    )


def _read(path: Path, limit: int) -> bytes:
    information = path.lstat()
    if (
        not stat.S_ISREG(information.st_mode)
        or information.st_nlink != 1
        or path.resolve() != path
    ):
        raise SkillError("技能资源需要是普通且独立的文件")
    with path.open("rb") as stream:
        value = stream.read(limit + 1)
    if len(value) > limit:
        raise SkillError("技能资源超过容量上限")
    return value


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    qualified: str
    description: str
    input_schema: dict[str, Any]
    command: tuple[str, ...]
    script: Path
    digest: str


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    description: str
    body: str
    mode: str
    context: str
    allowed_tools: tuple[str, ...]
    model: str | None
    source: str
    directory: Path | None
    version: str
    tools: tuple[ToolSpec, ...] = ()

    def render(self, args: str) -> str:
        if "$ARGUMENTS" in self.body:
            return self.body.replace("$ARGUMENTS", args)
        if args:
            return f"{self.body}\n\n## 用户请求\n\n{args}"
        return self.body

    def tool_name(self, name: str) -> str:
        return next((tool.qualified for tool in self.tools if tool.name == name), name)


def frontmatter(text: str, *, required: bool = True) -> tuple[dict, str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        if required:
            raise SkillError("缺少 YAML 元信息")
        return {}, text.strip()
    end = next(
        (idx for idx, line in enumerate(lines[1:], 1) if line.strip() == "---"), 0
    )
    if not end:
        raise SkillError("YAML 元信息没有结束")
    try:
        value = yaml.safe_load("".join(lines[1:end]))
    except yaml.YAMLError as error:
        raise SkillError("无效的 YAML 元信息") from error
    if not isinstance(value, dict):
        raise SkillError("YAML 元信息需要为对象")
    return value, "".join(lines[end + 1 :]).strip()


def _alias(meta: dict, key: str, alias: str, default: Any) -> Any:
    if key in meta and alias in meta and meta[key] != meta[alias]:
        raise SkillError(f"{key} 与 {alias} 冲突")
    return meta.get(key, meta.get(alias, default))


def _script_path(directory: Path, entry: str) -> Path:
    posix = PurePosixPath(entry)
    windows = PureWindowsPath(entry)
    if (
        not posix.parts
        or windows.drive
        or windows.root
        or posix.is_absolute()
        or ".." in windows.parts
        or "\\" in entry
        or ":" in entry
    ):
        raise SkillError("专属工具入口需要位于 references 目录")
    path = directory / "references" / Path(*posix.parts)
    if path.resolve() != path or path.suffix.casefold() not in {".py", ".ps1", ".sh"}:
        raise SkillError("专属工具入口无效或运行器不受支持")
    return path


def _tools(folder: Path, skill_name: str) -> tuple[bytes, tuple[ToolSpec, ...]]:
    from ..tool.skill_script import validate_schema

    manifest = folder / "tool.json"
    if not manifest.exists() and not manifest.is_symlink():
        return b"", ()
    source = _read(manifest, MAX_MANIFEST)
    try:
        rows = json.loads(source)
    except (ValueError, RecursionError) as error:
        raise SkillError("tool.json 无法解析") from error
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list) or len(rows) > 32:
        raise SkillError("tool.json 需要为工具数组，最多 32 项")
    tools = []
    names = set()
    for row in rows:
        if not isinstance(row, dict):
            raise SkillError("无效的专属工具定义")
        name, description, schema, command = (
            row.get(key)
            for key in (
                "name",
                "description",
                "input_schema",
                "command",
            )
        )
        if (
            not isinstance(name, str)
            or re.fullmatch("[a-z][a-z0-9_-]{0,23}", name) is None
            or name in names
        ):
            raise SkillError("无效或重复的专属工具名称")
        if (
            not isinstance(description, str)
            or not description.strip()
            or not isinstance(schema, dict)
            or schema.get("type") != "object"
        ):
            raise SkillError("专属工具需要说明和对象 Schema")
        if (
            not isinstance(command, list)
            or not command
            or not all(
                isinstance(item, str) and item and "\0" not in item for item in command
            )
        ):
            raise SkillError("专属工具入口需要参数数组")
        script = _script_path(folder, command[0])
        validate_schema(schema)
        digest = hashlib.sha256(_read(script, MAX_SCRIPT)).hexdigest()
        qualified = f"skill__{skill_name}__{name}"
        tools.append(
            ToolSpec(
                name, qualified, description, schema, tuple(command), script, digest
            )
        )
        names.add(name)
    return source, tuple(tools)


def parse_definition(raw: bytes, source: str, directory: Path | None = None) -> Skill:
    if len(raw) > MAX_MANIFEST:
        raise SkillError("SKILL.md 超过容量上限")
    meta, body = frontmatter(raw.decode("utf-8-sig"))
    name, description = meta.get("name"), meta.get("description")
    if (
        not _name(name)
        or not isinstance(description, str)
        or not description.strip()
        or "\n" in description
        or len(description) > 512
    ):
        raise SkillError("技能名称或说明无效")
    if not body or "\0" in body:
        raise SkillError("技能正文为空或含非法字符")
    mode = meta.get("mode", "inline")
    context = _alias(meta, "fork_context", "context", "none")
    allowed = _alias(meta, "allowed_tools", "allowedTools", [])
    model = meta.get("model")
    if mode not in ("inline", "fork") or context not in ("none", "recent", "full"):
        raise SkillError("无效的 mode 或 context")
    if (
        not isinstance(allowed, list)
        or len(allowed) > 64
        or not all(
            isinstance(item, str) and item and len(item) <= 128 for item in allowed
        )
    ):
        raise SkillError("allowed_tools 需要是工具名称数组")
    if model is not None and (not isinstance(model, str) or not model.strip()):
        raise SkillError("model 需要是本机模型名")
    tool_raw, tools = _tools(directory, name) if directory else (b"", ())
    version = hashlib.sha256(
        raw + b"\0" + tool_raw + b"".join(bytes.fromhex(tool.digest) for tool in tools)
    ).hexdigest()
    return Skill(
        name,
        description.strip(),
        body,
        mode,
        context,
        tuple(allowed),
        model.strip() if model else None,
        source,
        directory,
        version,
        tools,
    )


def parse_skill(directory: Path, source: str = "project") -> Skill:
    if directory.resolve() != directory:
        raise SkillError("技能目录路径重定向")
    return parse_definition(
        _read(directory / "SKILL.md", MAX_MANIFEST), source, directory
    )
