from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Lock
from time import monotonic
from uuid import uuid4

from ..command.builtins import register_builtins
from ..command.registry import CommandRegistry
from ..command.skills import management_command
from ..skills import Catalog, SkillError
from ..skills.install import InstallStage, local_package
from ..skills.parser import parse_definition
from ..skills.service import SkillService
from ..tool import Registry, new_default_registry

_MAX_PREVIEWS = 4
_PREVIEW_SECONDS = 600
_SKILL_TOOLS = frozenset({"load_skill", "install_skill"})


class SkillSettingsError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _reserved_names() -> frozenset[str]:
    commands = CommandRegistry()
    register_builtins(commands, include_review=False)
    commands.register(management_command())
    return commands.keys()


def build_skill_service(root: Path, registry: Registry) -> SkillService:
    service = SkillService(root, registry)
    service.reload(_reserved_names())
    return service


@dataclass(frozen=True)
class Preview:
    root: Path
    filename: str
    data: bytes
    expires: float


class SkillSettings:
    def __init__(self, *, user_home: Path | None = None) -> None:
        self.user_home = (user_home or Path.home()).resolve()
        self._previews: dict[str, Preview] = {}
        self._lock = Lock()

    def list(self, root: Path, registry: Registry) -> dict:
        catalog = Catalog(root, user_home=self.user_home)
        catalog.reload(registry.names() | _SKILL_TOOLS, _reserved_names())
        return {
            "skills": [
                {
                    "name": skill.name,
                    "description": skill.description,
                    "source": skill.source,
                    "mode": skill.mode,
                    "context": skill.context,
                    "allowed_tools": list(skill.allowed_tools),
                }
                for skill in catalog.items()
            ],
            "issues": [asdict(issue) for issue in catalog.issues],
        }

    def _prune_expired(self, now: float) -> None:
        for key, preview in tuple(self._previews.items()):
            if preview.expires <= now:
                del self._previews[key]

    def preview(self, root: Path, filename: str, data: bytes) -> dict:
        try:
            package = local_package(filename, data)
            skill = parse_definition(package[("SKILL.md",)], "user")
            if skill.name in _reserved_names():
                raise SkillError("技能名称与内置命令冲突")
        except (UnicodeError, RecursionError) as error:
            raise SkillSettingsError(
                422, "invalid_skill", "无法读取技能清单。"
            ) from error
        except SkillError as error:
            raise SkillSettingsError(422, "invalid_skill", str(error)) from error

        identifier = uuid4().hex
        now = monotonic()
        with self._lock:
            self._prune_expired(now)
            if len(self._previews) >= _MAX_PREVIEWS:
                raise SkillSettingsError(
                    409, "skill_preview_limit", "待确认的导入已满，请取消旧预览后重试。"
                )
            self._previews[identifier] = Preview(
                root, filename, data, now + _PREVIEW_SECONDS
            )
        return {
            "id": identifier,
            "name": skill.name,
            "description": skill.description,
            "files": sorted("/".join(parts) for parts in package),
        }

    def install(
        self, root: Path, identifier: str, *, registry: Registry | None = None
    ) -> dict:
        with self._lock:
            self._prune_expired(monotonic())
            preview = self._previews.get(identifier)
            if preview is None or preview.root != root:
                raise SkillSettingsError(
                    404, "skill_preview_missing", "技能预览已失效，请重新选择文件。"
                )
            del self._previews[identifier]

        package = local_package(preview.filename, preview.data)
        tools = (registry or new_default_registry(root)).names() | _SKILL_TOOLS
        directory = Catalog(root, user_home=self.user_home).user_directory
        stage = InstallStage(directory, package, tools)
        try:
            prepared = stage.prepare()
            if prepared.previous is not None:
                raise SkillSettingsError(
                    409, "skill_already_installed", "用户目录中已安装同名 Skill。"
                )
            stage.publish(prepared)
            return {"name": prepared.skill.name}
        except SkillError as error:
            raise SkillSettingsError(422, "invalid_skill", str(error)) from error
        except (OSError, RuntimeError, ValueError) as error:
            raise SkillSettingsError(
                422,
                "skill_install_failed",
                "无法安全安装 Skill，请检查技能包和用户目录。",
            ) from error
        finally:
            stage.close()

    def discard(self, root: Path, identifier: str) -> None:
        with self._lock:
            self._prune_expired(monotonic())
            preview = self._previews.get(identifier)
            if preview is not None and preview.root == root:
                del self._previews[identifier]
