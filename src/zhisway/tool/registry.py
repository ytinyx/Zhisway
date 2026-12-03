import asyncio
import json
from collections.abc import Collection, Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path
from typing import Any, Literal, Protocol

from ..llm import ToolDefinition
from .file_state_cache import FileStateCache

DEFAULT_TIMEOUT = 30.0
SKIP_DIRS = frozenset(
    {".git", ".venv", "node_modules", "__pycache__", ".tox", ".mypy_cache"}
)


@dataclass
class Result:
    content: str
    is_error: bool = False
    exit_code: int | None = None
    file_content: str | None = field(default=None, repr=False, compare=False)


class Tool(Protocol):
    category: Literal["read", "write", "command"]

    def name(self) -> str: ...

    def description(self) -> str: ...

    def parameters(self) -> dict[str, Any]: ...

    async def execute(self, args: str) -> Result: ...


def _reject_constant(value: str) -> None:
    raise ValueError("不支持非有限 JSON 数值")


def _parse_float(value: str) -> float:
    number = float(value)
    if not isfinite(number):
        _reject_constant(value)
    return number


def parse_arguments(args: str) -> dict[str, Any]:
    try:
        value = json.loads(
            args or "{}", parse_constant=_reject_constant, parse_float=_parse_float
        )
    except RecursionError:
        raise ValueError("工具参数嵌套过深") from None
    if not isinstance(value, dict):
        raise TypeError("工具参数必须是 JSON 对象")
    return value


class Registry:
    def __init__(self, *, file_state_cache: FileStateCache | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        self._deferred: set[str] = set()
        self._active: set[str] = set()
        self._file_state_cache = file_state_cache

    def invalidate_file_reads(self) -> None:
        if self._file_state_cache is not None:
            self._file_state_cache.invalidate()

    def register(self, tool: Tool, *, deferred: bool = False) -> None:
        name = tool.name()
        if name in self._tools:
            raise ValueError(f"工具名称重复：{name}")
        self._tools[name] = tool
        if deferred:
            self._deferred.add(name)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> frozenset[str]:
        return frozenset(self._tools)

    def relocated(self, root: Path) -> "Registry":
        from .skill_script import SkillScript

        compatible = {
            name
            for name, tool in self._tools.items()
            if name not in self._deferred
            and not isinstance(tool, SkillScript)
            and name not in {"load_skill", "install_skill"}
        }
        return self.scoped(
            compatible,
            keep_load_skill=False,
            keep_tool_search=False,
            local_files=new_default_registry(root),
        )

    def scoped(
        self,
        allowed: Collection[str] | None,
        extra: Iterable[Tool] = (),
        *,
        active: Collection[str] = (),
        inherit_active: bool = True,
        keep_load_skill: bool = True,
        keep_tool_search: bool = True,
        local_files: "Registry | None" = None,
    ) -> "Registry":
        from ..mcp.search import ToolSearch

        file_state = (
            self._file_state_cache
            if local_files is None
            else local_files._file_state_cache
        )
        view = Registry(file_state_cache=file_state)
        for name, tool in self._tools.items():
            if isinstance(tool, ToolSearch):
                continue
            if (
                allowed is None
                or name in allowed
                or (keep_load_skill and name == "load_skill")
            ):
                if local_files is not None and name in {
                    "read_file",
                    "write_file",
                    "edit_file",
                    "glob",
                    "grep",
                    "bash",
                }:
                    tool = local_files.get(name) or tool
                view.register(tool, deferred=name in self._deferred)
        for tool in extra:
            if tool.name() not in view._tools and (
                allowed is None or tool.name() in allowed
            ):
                view.register(tool)
        previously_active = self._active if inherit_active else set()
        view._active = view._deferred.intersection(previously_active | set(active))
        if (
            keep_tool_search
            and view._deferred
            and isinstance(self.get("tool_search"), ToolSearch)
        ):
            view.register(ToolSearch(view))
        return view

    def active_names(self) -> frozenset[str]:
        return frozenset(self._active)

    def definitions(self) -> list[ToolDefinition]:
        return [
            _definition(tool)
            for name, tool in self._tools.items()
            if name not in self._deferred or name in self._active
        ]

    def is_deferred(self, name: str) -> bool:
        return name in self._deferred

    def pending_names(self, *, read_only: bool = False) -> list[str]:
        return [
            name
            for name, tool in self._tools.items()
            if name in self._deferred
            and name not in self._active
            and (not read_only or tool.category == "read")
        ]

    def activate(self, names: list[str]) -> list[ToolDefinition]:
        found = [
            _definition(self._tools[name])
            for name in dict.fromkeys(names)
            if name in self._deferred
        ]
        self._active.update(item.name for item in found)
        return found

    def is_read_only(self, name: str) -> bool:
        tool = self.get(name)
        return tool is not None and tool.category == "read"

    def read_only_definitions(self) -> list[ToolDefinition]:
        return [item for item in self.definitions() if self.is_read_only(item.name)]

    def argument_error(self, name: str, args: str) -> Result | None:
        tool = self.get(name)
        if tool is None:
            return Result("未知工具", is_error=True)
        try:
            values = parse_arguments(args)
        except (TypeError, ValueError):
            return Result("工具参数必须是有效的 JSON 对象", is_error=True)
        return _argument_error(tool, values)

    async def execute(
        self, name: str, args: str, timeout: float = DEFAULT_TIMEOUT
    ) -> Result:
        tool = self.get(name)
        if tool is None:
            return Result("未知工具", is_error=True)
        return await execute_tool(tool, args, timeout)


async def execute_tool(
    tool: Tool, args: str, timeout: float = DEFAULT_TIMEOUT
) -> Result:
    try:
        values = parse_arguments(args)
    except (TypeError, ValueError):
        return Result("工具参数必须是有效的 JSON 对象", is_error=True)

    if invalid := _argument_error(tool, values):
        return invalid

    try:
        payload = json.dumps(values, ensure_ascii=False)
        return await _run_tool(tool, payload, timeout)
    except TimeoutError:
        return Result(f"工具执行超时（{timeout:g} 秒）", is_error=True)
    except PermissionError:
        return Result("工具没有访问权限", is_error=True)
    except OSError:
        return Result("工具的系统操作失败", is_error=True)
    except ValueError:
        return Result("工具的参数不能用于当前操作", is_error=True)


def _definition(tool: Tool) -> ToolDefinition:
    return ToolDefinition(tool.name(), tool.description(), tool.parameters())


def _argument_error(tool: Tool, values: dict[str, Any]) -> Result | None:
    schema = tool.parameters()
    for key in schema.get("required", ()):
        if key not in values:
            return Result(f"缺少工具参数：{key}", is_error=True)
    for key, shape in schema.get("properties", {}).items():
        if (
            key not in values
            or not isinstance(shape, dict)
            or shape.get("type") != "string"
        ):
            continue
        value = values[key]
        if not isinstance(value, str):
            return Result(f"工具参数必须是字符串：{key}", is_error=True)
        if len(value) < shape.get("minLength", 0):
            return Result(f"工具参数不能为空：{key}", is_error=True)
    return None


async def _run_tool(tool: Tool, payload: str, timeout: float) -> Result:
    task = asyncio.create_task(tool.execute(payload))
    try:
        done, _ = await asyncio.wait({task}, timeout=timeout)
        if task in done:
            return task.result()
        task.cancel()
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            owner = asyncio.current_task()
            if owner is not None and owner.cancelling():
                raise
            raise TimeoutError from None
    except asyncio.CancelledError:
        if not task.done() and not task.cancelling():
            task.cancel()
        return await task
    finally:
        if not task.done():
            if not task.cancelling():
                task.cancel()
            with suppress(asyncio.CancelledError, OSError):
                await task


def new_default_registry(work_dir: Path) -> Registry:
    from .bash import BashTool
    from .edit_file import EditFileTool
    from .glob_tool import GlobTool
    from .grep_tool import GrepTool
    from .read_file import ReadFileTool
    from .write_file import WriteFileTool

    file_state = FileStateCache()
    registry = Registry(file_state_cache=file_state)
    for tool in (
        ReadFileTool(work_dir, file_state_cache=file_state),
        WriteFileTool(work_dir, file_state_cache=file_state),
        EditFileTool(work_dir, file_state_cache=file_state),
        BashTool(work_dir),
        GlobTool(work_dir),
        GrepTool(work_dir),
    ):
        registry.register(tool)
    return registry
