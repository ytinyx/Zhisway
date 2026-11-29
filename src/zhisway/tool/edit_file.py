import asyncio
from pathlib import Path

from . import Result, parse_arguments
from .write_file import _resolve_target, _write_bytes


class _FileChangedError(OSError):
    pass


class EditFileTool:
    category = "write"

    def __init__(self, work_dir: Path) -> None:
        self._work_dir = work_dir

    def name(self) -> str:
        return "edit_file"

    def description(self) -> str:
        return (
            "编辑前先用 read_file 读取目标文件。编辑 UTF-8 文本时旧文本只能出现一次，"
            "空新文本表示删除。"
        )

    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_string": {"type": "string", "minLength": 1},
                "new_string": {"type": "string"},
            },
            "required": ["path", "old_string", "new_string"],
        }

    async def execute(self, args: str) -> Result:
        values = parse_arguments(args)
        target = await asyncio.to_thread(
            _resolve_target, self._work_dir / values["path"]
        )
        original = await asyncio.to_thread(target.read_bytes)
        try:
            content = original.decode("utf-8")
        except UnicodeDecodeError:
            return Result("文件包含无效的 UTF-8 文本", is_error=True)

        old = values["old_string"]
        matches = content.count(old)
        if matches == 0:
            return Result("未找到匹配的内容", is_error=True)
        if matches > 1:
            return Result(f"匹配到 {matches} 处，请提供更长的上下文", is_error=True)

        def check_current() -> None:
            try:
                current = target.read_bytes()
            except FileNotFoundError as error:
                raise _FileChangedError from error
            if current != original:
                raise _FileChangedError

        replacement = content.replace(old, values["new_string"], 1).encode("utf-8")
        try:
            await _write_bytes(target, replacement, check_current=check_current)
        except _FileChangedError:
            return Result("文件在替换前发生变化，请重新读取后再编辑", is_error=True)
        return Result(f"已编辑 {values['path']}，替换 1 处")
