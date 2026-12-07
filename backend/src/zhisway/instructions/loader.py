import os
import re
import subprocess
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from tempfile import TemporaryFile

from rich.markdown import Markdown

from ..permission.sandbox import is_protected_setting, protected_setting_paths

_PROJECT_FILES = ("ZHISWAY.md", "AGENTS.md", ".zhisway/ZHISWAY.md")
_USER_FILES = ("ZHISWAY.md", "AGENTS.md")
_MAX_INCLUDE_DEPTH = 5
_INCLUDE = re.compile(r"@include\s+(.+)|@((?:\./|\.\./|~/|/).+)")


class _RejectedInstruction(ValueError):
    """Carries a diagnostic safe to render without the rejected path or data."""


def _configuration_root(path: Path) -> Path:
    parent = path.parent
    return parent.parent if parent.name.casefold() == ".zhisway" else parent


def _configuration_targets(roots: tuple[Path, ...]) -> frozenset[str]:
    targets: set[str] = set()
    for root in roots:
        for path in protected_setting_paths(root):
            try:
                targets.add(path.resolve(strict=True).as_posix().casefold())
            except (OSError, RuntimeError, ValueError):
                continue
    return frozenset(targets)


@dataclass(frozen=True)
class _Scope:
    root: Path
    home: Path
    protected_targets: frozenset[str]

    def resolve(self, source: Path) -> Path:
        # Check the named path before resolve() drops any protected symlink name.
        lexical = Path(os.path.normpath(source))
        local_root = _configuration_root(lexical)
        if is_protected_setting(None, lexical.relative_to(local_root).as_posix()):
            raise _RejectedInstruction("受保护配置")

        target = source.resolve(strict=True)
        if not target.is_relative_to(self.root):
            raise _RejectedInstruction("路径越界")

        local_root = _configuration_root(target)
        if (
            target.as_posix().casefold() in self.protected_targets
            or is_protected_setting(
                local_root, target.relative_to(local_root).as_posix()
            )
        ):
            raise _RejectedInstruction("受保护配置")
        if not target.is_file():
            raise _RejectedInstruction("需要普通文件")
        return target


def _is_excluded_directory(path: Path, roots: tuple[Path, ...]) -> bool:
    if any(path.is_relative_to(root) for root in roots):
        return True
    # Windows path aliases can survive resolve() with a different spelling.
    for ancestor in (path, *path.parents):
        try:
            if any(ancestor.samefile(root) for root in roots):
                return True
        except FileNotFoundError:
            continue
    return False


def _find_git(project_dir: Path) -> Path | None:
    excluded = (Path.cwd().resolve(), project_dir)
    name = "git.exe" if os.name == "nt" else "git"
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        folder = Path(os.path.normpath(entry.strip('"')))
        if not folder.is_absolute():
            continue
        try:
            if _is_excluded_directory(folder, excluded):
                continue
            folder = folder.resolve(strict=True)
            if _is_excluded_directory(folder, excluded):
                continue
            program = (folder / name).resolve(strict=True)
            if _is_excluded_directory(program.parent, excluded):
                continue
            if os.name == "nt" and program.suffix.casefold() != ".exe":
                continue
            if program.is_file() and os.access(program, os.X_OK):
                return program
        except (OSError, RuntimeError, ValueError):
            continue
    return None


def _project_directories(work_dir: Path) -> tuple[Path, ...]:
    directories = (work_dir, *work_dir.parents)
    for index, directory in enumerate(directories):
        try:
            (directory / ".git").lstat()
        except FileNotFoundError:
            continue
        except OSError:
            break
        # A malformed nearer marker must not expand the search to a parent repository.
        overrides = {
            "GIT_DIR",
            "GIT_COMMON_DIR",
            "GIT_WORK_TREE",
            "GIT_IMPLICIT_WORK_TREE",
        }
        env = {key: value for key, value in os.environ.items() if key not in overrides}
        try:
            git = _find_git(directory)
            if git is None:
                break
            # A Windows Git launcher can leave a child holding pipe handles after
            # a timeout. A file keeps the bounded probe from joining pipe readers.
            with TemporaryFile() as output:
                subprocess.run(
                    [str(git), "rev-parse", "--show-toplevel"],
                    executable=str(git),
                    cwd=directory,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    env=env,
                    timeout=2,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                output.seek(0)
                root = output.read(131072).decode("utf-8").rstrip("\r\n")
            if Path(root).resolve(strict=True) == directory:
                return directories[: index + 1]
        except (OSError, RuntimeError, UnicodeError, subprocess.SubprocessError):
            pass
        break
    return (work_dir,)


def _expand_include(
    value: str, source: Path, scope: _Scope, ancestry: tuple[Path, ...]
) -> str:
    reference = scope.home / value[2:] if value.startswith("~/") else Path(value)
    try:
        target = scope.resolve(source.parent / reference)
        if target in ancestry:
            raise _RejectedInstruction("引用环路")
        if len(ancestry) >= _MAX_INCLUDE_DEPTH:
            raise _RejectedInstruction("超出引用深度")
        return _read_instruction(target, scope, (*ancestry, target))
    except FileNotFoundError:
        return ""
    except _RejectedInstruction as error:
        return f"<!-- 指令引用跳过（{error}） -->"
    except (OSError, RuntimeError, ValueError):
        return "<!-- 指令引用跳过（无法读取文件） -->"


def _read_instruction(source: Path, scope: _Scope, ancestry: tuple[Path, ...]) -> str:
    data = source.read_bytes()
    if b"\0" in data[:512]:
        raise _RejectedInstruction("二进制文件")
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _RejectedInstruction("UTF-8 解码失败") from None

    fenced_lines = {
        index
        for token in Markdown(content).parsed
        if token.type == "fence" and token.map is not None
        for index in range(*token.map)
    }
    rendered: list[str] = []
    for index, line in enumerate(StringIO(content, newline="")):
        if index in fenced_lines:
            rendered.append(line)
            continue

        body = line.rstrip("\r\n")
        include = _INCLUDE.fullmatch(body.strip())
        if not include:
            rendered.append(line)
            continue
        value = include.group(1) or include.group(2)
        expanded = _expand_include(value, source, scope, ancestry)
        if expanded:
            rendered.append(expanded)
            if not expanded.endswith(("\n", "\r")):
                rendered.append(line[len(body) :])
    return "".join(rendered)


def load_instructions(work_dir: Path, *, user_home: Path | None = None) -> str:
    """Load a snapshot of project and user instructions in descending precedence."""
    work_dir = work_dir.resolve()
    home = (Path.home() if user_home is None else user_home).resolve()
    directories = _project_directories(work_dir)
    protected_targets = _configuration_targets((*directories, home))
    project = _Scope(directories[-1], home, protected_targets)
    # Keep the user boundary anchored in the home directory even if .zhisway is a link.
    user = _Scope(home / ".zhisway", home, protected_targets)
    project_paths = [
        work_dir / "ZHISWAY.local.md",
        *(directory / file for directory in directories for file in _PROJECT_FILES),
    ]
    user_paths = [user.root / file for file in _USER_FILES]
    sections: list[str] = []
    seen: set[Path] = set()
    for scope, paths in ((project, project_paths), (user, user_paths)):
        for source in paths:
            try:
                target = scope.resolve(source)
                if target in seen:
                    continue
                content = _read_instruction(target, scope, (target,)).strip("\r\n")
            except (OSError, RuntimeError, ValueError):
                continue
            seen.add(target)
            if content.strip():
                label = (
                    "~/" + source.relative_to(home).as_posix()
                    if scope is user
                    else source.relative_to(project.root).as_posix()
                )
                sections.append(f"### {label}\n\n{content}")
    if not sections:
        return ""
    return "\n\n".join(
        [
            "以下指令按优先级从高到低排列。同一事项发生冲突时，优先遵循靠前的指令。",
            *sections,
        ]
    )
