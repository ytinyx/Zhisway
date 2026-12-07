import re
from functools import partial
from pathlib import Path

from ..skills.parser import MAX_MANIFEST, SkillError, frontmatter
from .command import Command, Kind
from .ui import UI

_COMPONENT = re.compile(r"[a-z0-9_][a-z0-9_-]{0,31}")


async def _run(name: str, body: str, ui: UI, args: str) -> None:
    expanded = body.replace("$ARGUMENTS", args)
    if args and "$ARGUMENTS" not in body:
        expanded += "\n\n## 用户参数\n" + args
    await ui.run("markdown-prompt", f"## 本机 Markdown 命令 /{name}\n\n{expanded}")


def _read(path: Path, root: Path) -> Command:
    if path.resolve() != path or not path.is_file():
        raise SkillError("命令模板需要为普通文件")
    parts = [*path.relative_to(root).parts[:-1], path.stem]
    if len(parts) > 4 or not all(
        _COMPONENT.fullmatch(part.casefold()) for part in parts
    ):
        raise SkillError("命令模板路径不能转换为命令名")
    name = ":".join(parts).casefold()
    with path.open("rb") as stream:
        raw = stream.read(MAX_MANIFEST + 1)
    if len(raw) > MAX_MANIFEST:
        raise SkillError("命令模板超过大小上限")
    meta, body = frontmatter(raw.decode("utf-8-sig"), required=False)
    description = meta.get("description", "运行本机 Markdown 模板")
    aliases = meta.get("aliases", [])
    hint = meta.get("argument_hint", meta.get("argument-hint", "[参数]"))
    if (
        not body
        or "\0" in body
        or not isinstance(description, str)
        or not description.strip()
        or len(description) > 512
        or "\n" in description
        or not isinstance(hint, str)
        or len(hint) > 128
        or "\n" in hint
        or not isinstance(aliases, list)
        or len(aliases) > 16
        or not all(
            isinstance(alias, str)
            and len(alias) <= 128
            and all(_COMPONENT.fullmatch(part) for part in alias.split(":"))
            for alias in aliases
        )
    ):
        raise SkillError("命令模板元信息无效")
    return Command(
        name,
        f"{description} [markdown]",
        Kind.PROMPT,
        partial(_run, name, body),
        aliases=tuple(aliases),
        usage=f"/{name} {hint}".rstrip(),
    )


def discover_markdown(
    work_dir: Path, user_home: Path
) -> tuple[tuple[Command, ...], tuple[str, ...]]:
    commands = {}
    issues = []
    for label, base in (("user", user_home), ("project", work_dir)):
        root = base / ".zhisway" / "commands"
        try:
            if not root.exists() or root.resolve() != root:
                continue
            paths = sorted(root.rglob("*.md"))
        except OSError:
            issues.append(f"Markdown 命令（{label}）目录无法读取")
            continue
        candidates: dict[str, list[Command]] = {}
        for path in paths:
            try:
                command = _read(path, root)
            except (OSError, ValueError, RuntimeError) as error:
                reason = (
                    str(error)
                    if isinstance(error, SkillError)
                    else "无法读取 UTF-8 模板"
                )
                issues.append(
                    f"Markdown 命令 {path.relative_to(root)}（{label}）{reason}"
                )
                continue
            candidates.setdefault(command.name, []).append(command)
        for name, group in candidates.items():
            if len(group) == 1:
                commands[name] = group[0]
            else:
                issues.append(f"Markdown 命令 /{name}（{label}）同级模板重名")
    return tuple(commands[name] for name in sorted(commands)), tuple(issues)
