import asyncio
import re
from pathlib import Path

from . import Result, parse_arguments
from .write_file import _resolve_target, _write_bytes

_LINE_ENDING = re.compile(rb"(\r?\n)")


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
            "可直接使用读取结果中去掉行号的多行文本，空新文本表示删除。"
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
            original.decode("utf-8")
        except UnicodeDecodeError:
            return Result("文件包含无效的 UTF-8 文本", is_error=True)

        old = values["old_string"].encode("utf-8")
        start, end, count = _matching_range(original, old)
        if count == 0:
            return Result("未找到匹配的内容", is_error=True)
        if count > 1:
            return Result(f"匹配到 {count} 处，请提供更长的上下文", is_error=True)

        def check_current() -> None:
            try:
                current = target.read_bytes()
            except FileNotFoundError as error:
                raise _FileChangedError from error
            if current != original:
                raise _FileChangedError

        replacement = _preserve_line_endings(
            values["new_string"].encode("utf-8"), original[start:end], original
        )
        updated = original[:start] + replacement + original[end:]
        try:
            await _write_bytes(target, updated, check_current=check_current)
        except _FileChangedError:
            return Result("文件在替换前发生变化，请重新读取后再编辑", is_error=True)
        return Result(f"已编辑 {values['path']}，替换 1 处")


def _matching_range(original: bytes, old: bytes) -> tuple[int, int, int]:
    parts = _LINE_ENDING.split(old)
    if b"\n" not in parts:
        start = original.find(old)
        return start, start + len(old), original.count(old)

    # ReadFile displays all line breaks as LF. Keep explicit CRLF in the search literal.
    pattern = b"".join(
        rb"\r?\n" if part == b"\n" else re.escape(part) for part in parts
    )
    matches = re.finditer(pattern, original)
    match = next(matches, None)
    if match is None:
        return 0, 0, 0
    return match.start(), match.end(), 1 + sum(1 for _ in matches)


def _preserve_line_endings(
    replacement: bytes, matched: bytes, original: bytes
) -> bytes:
    if b"\n" not in replacement:
        return replacement
    endings = _LINE_ENDING.findall(matched)
    default = b"\n"
    if endings:
        default = endings[0]
    elif (first_ending := _LINE_ENDING.search(original)) is not None:
        default = first_ending.group()
    parts = _LINE_ENDING.split(replacement)
    for line, index in enumerate(range(1, len(parts), 2)):
        if parts[index] == b"\n":
            parts[index] = endings[line] if line < len(endings) else default
    return b"".join(parts)
