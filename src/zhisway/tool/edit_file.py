import asyncio
import re
from contextlib import nullcontext
from pathlib import Path

from . import Result, parse_arguments
from .file_state_cache import FileStateCache, FileStateError, require_unchanged
from .read_file import TRUNCATION
from .write_file import _resolve_target, _write_bytes

_LINE_ENDING = re.compile(rb"(\r?\n)")
_CONTEXT_LINES = 3
_MAX_CHANGED_LINES_PER_SIDE = 96
_MAX_PREVIEW_LINE_BYTES = 1024


class EditFileTool:
    category = "write"

    def __init__(
        self, work_dir: Path, *, file_state_cache: FileStateCache | None = None
    ) -> None:
        self._work_dir = work_dir
        self._file_state_cache = file_state_cache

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
        cache = self._file_state_cache
        lock = cache.write_lock if cache is not None else nullcontext()
        try:
            async with lock:
                expected = (
                    await cache.require_read(target) if cache is not None else None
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
                    return Result(
                        f"匹配到 {count} 处，请提供更长的上下文", is_error=True
                    )

                def check_current() -> None:
                    message = "文件在替换前发生变化，请重新读取后再编辑"
                    try:
                        current = target.read_bytes()
                    except FileNotFoundError as error:
                        raise FileStateError(message) from error
                    if current != original:
                        raise FileStateError(message)
                    if cache is not None:
                        require_unchanged(target, expected)

                matched = original[start:end]
                replacement = _preserve_line_endings(
                    values["new_string"].encode("utf-8"), matched, original
                )
                updated = original[:start] + replacement + original[end:]
                preview = (
                    _change_preview(
                        original, updated, start, end, start + len(replacement)
                    )
                    if matched != replacement
                    else ""
                )
                version = await _write_bytes(
                    target, updated, check_current=check_current
                )
                if cache is not None:
                    cache.record(target, version)
        except FileStateError as error:
            return Result(str(error), is_error=True)
        return Result(f"已编辑 {values['path']}，替换 1 处{preview}")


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


def _change_preview(
    original: bytes, updated: bytes, start: int, old_end: int, new_end: int
) -> str:
    changed_start = original.rfind(b"\n", 0, start) + 1
    context_start = changed_start
    for _ in range(_CONTEXT_LINES):
        context_start = original.rfind(b"\n", 0, max(0, context_start - 1)) + 1

    # The first unchanged following line must begin at a line boundary on both sides.
    if (old_end and original[old_end - 1 : old_end] != b"\n") or (
        new_end and updated[new_end - 1 : new_end] != b"\n"
    ):
        newline = original.find(b"\n", old_end)
        suffix_bytes = (len(original) if newline == -1 else newline + 1) - old_end
        old_end += suffix_bytes
        new_end += suffix_bytes

    context_end = new_end
    for _ in range(_CONTEXT_LINES):
        newline = updated.find(b"\n", context_end)
        if newline == -1:
            context_end = len(updated)
            break
        context_end = newline + 1

    changed_line = original.count(b"\n", 0, changed_start) + 1
    before_line = changed_line - original.count(b"\n", context_start, changed_start)
    after_line = changed_line + updated.count(b"\n", changed_start, new_end)
    segments = (
        (original, context_start, changed_start, before_line, " ", _CONTEXT_LINES),
        (
            original,
            changed_start,
            old_end,
            changed_line,
            "-",
            _MAX_CHANGED_LINES_PER_SIDE,
        ),
        (
            updated,
            changed_start,
            new_end,
            changed_line,
            "+",
            _MAX_CHANGED_LINES_PER_SIDE,
        ),
        (updated, new_end, context_end, after_line, " ", _CONTEXT_LINES),
    )
    preview = []
    truncated = False
    for segment in segments:
        lines, clipped = _preview_lines(*segment)
        preview.extend(lines)
        truncated |= clipped
    return "\n" + "\n".join(preview) + (TRUNCATION if truncated else "")


def _preview_lines(
    data: bytes, start: int, end: int, first_line: int, prefix: str, limit: int
) -> tuple[list[str], bool]:
    lines = []
    truncated = False
    for number in range(first_line, first_line + limit):
        if start >= end:
            break
        newline = data.find(b"\n", start, end)
        line_end = end if newline == -1 else newline
        body_end = line_end
        if newline > start and data[newline - 1 : newline] == b"\r":
            body_end -= 1
        clipped = body_end - start > _MAX_PREVIEW_LINE_BYTES
        text = data[start : min(body_end, start + _MAX_PREVIEW_LINE_BYTES)].decode(
            "utf-8", errors="ignore"
        )
        lines.append(f"{prefix} {number:4d}\t{text}{'…' if clipped else ''}")
        truncated |= clipped
        start = line_end + 1
    return lines, truncated or start < end
