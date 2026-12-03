import re
from dataclasses import dataclass
from pathlib import Path

from ..permission.sandbox import is_protected_setting

_PROJECT_FILES = ("ZHISWAY.md", "AGENTS.md", ".zhisway/ZHISWAY.md")
_USER_FILES = ("ZHISWAY.md", "AGENTS.md")
_MAX_INCLUDE_DEPTH = 5
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_INCLUDE = re.compile(r"@include\s+(.+)|@((?:\./|\.\./|~/|/).+)")


class _RejectedInstruction(ValueError):
    """Carries a diagnostic safe to render without the rejected path or data."""


@dataclass(frozen=True)
class _Scope:
    root: Path
    home: Path
    configuration_roots: tuple[Path, ...]

    def resolve(self, source: Path) -> Path:
        target = source.resolve(strict=True)
        if not target.is_relative_to(self.root):
            raise _RejectedInstruction("路径越界")

        # Some instructions are in subdirectories with their own project config.
        parent = target.parent
        local_root = parent.parent if parent.name.casefold() == ".zhisway" else parent
        for root in dict.fromkeys((*self.configuration_roots, local_root)):
            if target.is_relative_to(root) and is_protected_setting(
                root, target.relative_to(root).as_posix()
            ):
                raise _RejectedInstruction("受保护配置")
        if not target.is_file():
            raise _RejectedInstruction("需要普通文件")
        return target


def _project_directories(work_dir: Path) -> tuple[Path, ...]:
    directories = (work_dir, *work_dir.parents)
    for index, directory in enumerate(directories):
        marker = directory / ".git"
        try:
            if marker.is_dir() or marker.is_file():
                return directories[: index + 1]
        except OSError:
            continue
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

    rendered: list[str] = []
    fence = ""
    for line in content.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        marker = _FENCE.fullmatch(body)
        if fence:
            if marker:
                delimiter, trailing = marker.groups()
                if delimiter.startswith(fence) and not trailing.strip():
                    fence = ""
            rendered.append(line)
            continue
        if marker:
            delimiter, trailing = marker.groups()
            if delimiter[0] == "~" or delimiter[0] not in trailing:
                fence = delimiter
                rendered.append(line)
                continue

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
    project = _Scope(directories[-1], home, directories)
    # Keep the user boundary anchored in the home directory even if .zhisway is a link.
    user = _Scope(home / ".zhisway", home, (home,))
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
