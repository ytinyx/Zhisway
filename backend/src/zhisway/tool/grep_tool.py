import asyncio
import multiprocessing
import re
from collections.abc import Iterator
from multiprocessing.connection import Connection
from pathlib import Path
from typing import BinaryIO

from . import Result, parse_arguments
from .glob_tool import MAX_MATCHES, matching_files
from .read_file import MAX_TEXT_BYTES, TRUNCATION

MAX_LINE_BYTES = 1024 * 1024
_INCOMPLETE = "有超过 1 MiB 的行，未完整搜索。"


class GrepTool:
    category = "read"

    def __init__(self, work_dir: Path) -> None:
        self._work_dir = work_dir

    def name(self) -> str:
        return "grep"

    def description(self) -> str:
        return "在文件中搜索 Python 正则，返回相对路径、行号和内容。"

    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string", "default": "."},
                "glob": {"type": "string"},
            },
            "required": ["pattern"],
        }

    async def execute(self, args: str) -> Result:
        values = parse_arguments(args)
        try:
            regex = re.compile(values["pattern"])
        except re.error:
            return Result("正则表达式无效", is_error=True)

        root = self._work_dir / values.get("path", ".")
        if not await asyncio.to_thread(root.is_dir):
            return Result("搜索目录不存在或不可访问", is_error=True)
        mask = values.get("glob") or "*"
        if len(Path(mask).parts) == 1:
            mask = "**/" + mask

        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        with receiver, sender:
            worker = context.Process(
                target=_scan_in_child, args=(sender, root, mask, regex, self._work_dir)
            )
            worker.start()
            sender.close()
            try:
                return await asyncio.to_thread(receiver.recv)
            except EOFError:
                return Result("搜索进程提前退出", is_error=True)
            finally:
                if worker.is_alive():
                    worker.terminate()
                await asyncio.to_thread(worker.join)
                worker.close()


def _scan_in_child(
    sender: Connection, root: Path, mask: str, regex: re.Pattern[str], work_dir: Path
) -> None:
    with sender:
        try:
            result = _scan(root, mask, regex, work_dir)
        except (NotImplementedError, ValueError):
            result = Result("无效的文件匹配模式", is_error=True)
        except OSError:
            result = Result("无法搜索指定目录", is_error=True)
        sender.send(result)


def _scan(root: Path, mask: str, regex: re.Pattern[str], work_dir: Path) -> Result:
    matches: list[bytes] = []
    used = 0
    incomplete = False
    truncated = False
    paths = sorted(
        matching_files(root, mask, project_root=work_dir),
        key=lambda path: path.relative_to(root).as_posix(),
    )
    for path in paths:
        relative = path.relative_to(root).as_posix()
        try:
            with path.open("rb") as file:
                if b"\0" in file.peek(512)[:512]:
                    continue
                for number, data in enumerate(_source_lines(file), 1):
                    if data is None:
                        incomplete = True
                        continue
                    line = data.decode("utf-8", errors="replace")
                    if regex.search(line) is None:
                        continue
                    match = f"{relative}:{number}:{line}".encode()
                    if len(matches) == MAX_MATCHES:
                        truncated = True
                        break
                    available = MAX_TEXT_BYTES - used - bool(matches)
                    matches.append(match[:available])
                    used += len(match) + (len(matches) > 1)
                    if len(match) > available:
                        truncated = True
                        break
        except OSError:
            continue
        if truncated:
            break

    text = b"\n".join(matches) or "无命中".encode()
    notice = ("\n" + _INCOMPLETE).encode() if incomplete else b""
    if truncated or len(text) + len(notice) > MAX_TEXT_BYTES:
        tail = notice + TRUNCATION.encode()
        text = text[: MAX_TEXT_BYTES - len(tail)]
        return Result(text.decode("utf-8", errors="ignore") + tail.decode())
    return Result((text + notice).decode())


def _source_lines(file: BinaryIO) -> Iterator[bytes | None]:
    read_size = MAX_LINE_BYTES + 2
    while line := file.readline(read_size):
        body = line.removesuffix(b"\n").removesuffix(b"\r")
        if len(body) <= MAX_LINE_BYTES and (
            len(line) < read_size or line.endswith(b"\n")
        ):
            yield body
            continue
        while line and not line.endswith(b"\n"):
            line = file.readline(read_size)
        yield None
