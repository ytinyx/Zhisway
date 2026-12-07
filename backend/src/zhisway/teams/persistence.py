import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import sleep

from ..storage import atomic_write_text, try_file_lock
from .models import Team, TeamError, identifier, key, slug


def safe_path(path: Path) -> Path:
    resolved = path.resolve()
    if (
        len(path.drive) == 2
        and resolved.drive.casefold() == ("\\\\?\\" + path.drive).casefold()
    ):
        # Windows can add a device prefix while a sibling thread creates the lock.
        resolved = Path(str(resolved)[4:])
    if resolved != path or path.is_symlink() or path.is_junction():
        raise TeamError("团队存档路径发生重定向。")
    return path


@contextmanager
def locked(path: Path) -> Iterator[None]:
    try:
        safe_path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(30):
            handle = try_file_lock(path)
            if handle is not None:
                break
            sleep(0.01)
        else:
            raise TeamError("团队存储正在写入，请重试。")
    except OSError as error:
        raise TeamError("无法取得团队存储锁。") from error
    try:
        yield
    finally:
        handle.close()


def read(path: Path, default: dict | None = None) -> dict:
    try:
        data = json.loads(safe_path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise TypeError
        return data
    except FileNotFoundError:
        if default is not None:
            return default
        raise TeamError("团队记录不存在。") from None
    except (OSError, ValueError, TypeError) as error:
        raise TeamError("团队记录无法读取或已损坏。") from error


def write(path: Path, data: dict) -> None:
    try:
        safe_path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(data, ensure_ascii=True, indent=2) + "\n"
        for attempt in range(11):
            try:
                atomic_write_text(safe_path(path), content)
                return
            except PermissionError as error:
                # Windows readers can temporarily prevent an atomic replacement.
                if attempt == 10 or getattr(error, "winerror", None) not in (5, 32, 33):
                    raise
                sleep(0.02)
    except OSError as error:
        raise TeamError("无法保存团队记录。") from error


class TeamStore:
    def __init__(self, root: Path, repository: str) -> None:
        self.root = root.resolve() / ".zhisway" / "teams"
        self.repository = repository
        self.errors: list[str] = []
        safe_path(self.root).mkdir(parents=True, exist_ok=True)

    def path(self, name: str) -> Path:
        return safe_path(self.root / key(name) / "config.json")

    def list(self) -> list[Team]:
        self.errors.clear()
        teams = []
        for entry in sorted(self.root.iterdir()):
            if entry.name.startswith(".") or not entry.is_dir():
                continue
            try:
                teams.append(self.get(entry.name))
            except TeamError as error:
                self.errors.append(f"{entry.name}：{error}")
        return teams

    def get(self, name: str) -> Team:
        try:
            team = Team.load(read(self.path(name)))
        except (KeyError, TypeError, AttributeError) as error:
            raise TeamError("团队登记内容无效。") from error
        if team.repository != self.repository or team.slug != name:
            raise TeamError("团队登记与当前仓库不匹配。")
        return team

    def create(self, name: str, lead: str, archive: Path, target: str) -> Team:
        base = slug(name)
        with locked(self.root / ".index.lock"):
            occupied = {item.name.casefold() for item in self.root.iterdir()}
            candidate = base
            suffix = 2
            while candidate in occupied:
                end = f"-{suffix}"
                candidate = base[: 32 - len(end)].rstrip("-") + end
                suffix += 1
            team = Team(
                identifier(),
                candidate,
                name,
                self.repository,
                lead,
                str(archive),
                target,
            )
            path = self.path(candidate)
            try:
                path.parent.mkdir()
                write(path, team.record())
            except BaseException:
                if path.parent.is_dir() and not any(path.parent.iterdir()):
                    path.parent.rmdir()
                raise
            return team

    def save(self, team: Team) -> None:
        path = self.path(team.slug)
        with locked(path.with_suffix(".lock")):
            stored = self.get(team.slug)
            if stored.id != team.id:
                raise TeamError("团队身份已变化。")
            write(path, team.record())
