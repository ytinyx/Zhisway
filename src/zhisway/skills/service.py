from __future__ import annotations

from collections.abc import Callable, Collection
from pathlib import Path

from ..tool import Registry
from ..tool.install_skill import InstallSkillTool
from ..tool.load_skill import LoadSkillTool
from .catalog import Catalog
from .parser import Skill, SkillError


class SkillService:
    def __init__(
        self, work_dir: Path, registry: Registry, *, user_home: Path | None = None
    ) -> None:
        self.catalog = Catalog(work_dir, user_home=user_home)
        self.registry = registry
        registry.register(LoadSkillTool())
        registry.register(InstallSkillTool())
        self._reserved: frozenset[str] = frozenset()
        self.on_reload: Callable[[], None] | None = None

    def reload(self, reserved: Collection[str] | None = None) -> None:
        if reserved is not None:
            self._reserved = frozenset(reserved)
        self.catalog.reload(self.registry.names(), self._reserved)
        if self.on_reload is not None:
            self.on_reload()

    def skill(self, name: str) -> Skill:
        previous = self.catalog.find(name)
        if previous is not None and previous.directory is not None:
            self.reload()
        skill = self.catalog.find(name)
        if skill is None:
            raise SkillError(f"未知技能：{name}")
        return skill

    def versions(self) -> dict[str, str]:
        return {skill.name: skill.version for skill in self.catalog.items()}

    def check_install_name(self, name: str) -> None:
        if name in self._reserved:
            raise SkillError("安装技能名与现有命令冲突")

    def catalog_text(self) -> str:
        skills = self.catalog.items()
        if not skills:
            return ""
        names = "\n".join(f"- {item.name}: {item.description}" for item in skills)
        return "## 可用技能\n" + names + "\n匹配任务时先调用 load_skill。"
