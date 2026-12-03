from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from .parser import Skill, SkillError, parse_definition, parse_skill


@dataclass(frozen=True, slots=True)
class Issue:
    name: str
    source: str
    message: str


class Catalog:
    def __init__(self, work_dir: Path, *, user_home: Path | None = None) -> None:
        self.work_dir = work_dir.resolve()
        self.user_home = (user_home if user_home is not None else Path.home()).resolve()
        self._items: dict[str, Skill] = {}
        self.issues: tuple[Issue, ...] = ()

    @property
    def user_directory(self) -> Path:
        return self.user_home / ".zhisway" / "skills"

    def items(self) -> tuple[Skill, ...]:
        return tuple(self._items[name] for name in sorted(self._items))

    def find(self, name: str) -> Skill | None:
        return self._items.get(name.casefold())

    def reload(
        self, available_tools: Collection[str], reserved: Collection[str] = ()
    ) -> None:
        issues: list[Issue] = []
        definitions: dict[str, Skill] = {}
        sources = (
            ("builtin", files("zhisway.skills.builtins")),
            ("user", self.user_directory),
            ("project", self.work_dir / ".zhisway" / "skills"),
        )
        for source, directory in sources:
            try:
                if isinstance(directory, Path) and (
                    not directory.exists() or directory.resolve() != directory
                ):
                    continue
                entries = sorted(directory.iterdir(), key=lambda path: path.name)
            except OSError:
                issues.append(Issue("", source, "无法读取技能目录"))
                continue
            candidates: dict[str, list[Skill]] = {}
            for entry in entries:
                if not entry.is_dir() or entry.name.startswith((".", "_")):
                    continue
                try:
                    if source == "builtin":
                        manifest = entry.joinpath("SKILL.md")
                        if not manifest.is_file():
                            continue
                        skill = parse_definition(manifest.read_bytes(), source)
                    else:
                        skill = parse_skill(entry, source)
                except (OSError, RuntimeError, ValueError) as error:
                    message = (
                        str(error)
                        if isinstance(error, SkillError)
                        else "无法读取技能清单"
                    )
                    issues.append(Issue(entry.name, source, message))
                    continue
                candidates.setdefault(skill.name, []).append(skill)
            for name, group in candidates.items():
                if len(group) != 1 or name in reserved:
                    issues.append(Issue(name, source, "技能名称与命令或同级技能冲突"))
                    continue
                skill = group[0]
                if (
                    missing := {skill.tool_name(tool) for tool in skill.allowed_tools}
                    - set(available_tools)
                    - {tool.qualified for tool in skill.tools}
                ):
                    issues.append(
                        Issue(
                            name,
                            source,
                            f"工具依赖未注册：{', '.join(sorted(missing))}",
                        )
                    )
                    continue
                definitions[name] = skill
        self._items, self.issues = definitions, tuple(issues)
