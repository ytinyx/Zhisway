from dataclasses import dataclass, field

from .parser import Skill, SkillError


@dataclass
class ActiveSkills:
    entries: dict[str, tuple[Skill, str]] = field(default_factory=dict)
    running: list[str] = field(default_factory=list)

    def begin_turn(self) -> None:
        self.running.clear()

    def activate(self, skill: Skill, body: str) -> None:
        if skill.name not in self.running and len(self.running) >= 3:
            raise SkillError("本轮技能作用域超过 3 层")
        self.entries[skill.name] = (skill, body)
        if skill.name not in self.running:
            self.running.append(skill.name)

    def refresh(self, valid: dict[str, str]) -> None:
        for name, (skill, _) in tuple(self.entries.items()):
            if valid.get(name) != skill.version and name not in self.running:
                del self.entries[name]

    def current(self) -> tuple[Skill, ...]:
        return tuple(self.entries[name][0] for name in self.running)

    @property
    def allowed(self) -> frozenset[str] | None:
        scopes = [
            {skill.tool_name(name) for name in skill.allowed_tools}
            for skill in self.current()
            if skill.allowed_tools
        ]
        return frozenset(set.intersection(*scopes)) if scopes else None

    def render(self) -> str:
        if not self.entries:
            return ""
        parts = ["## 已激活技能", "继续执行技能前请在本轮调用 load_skill。"]
        parts.extend(f"### {name}\n{body}" for name, (_, body) in self.entries.items())
        return "\n\n".join(parts)
