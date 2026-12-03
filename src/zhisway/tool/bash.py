import asyncio
import codecs
import os
import signal
import sys
from collections.abc import Callable
from contextlib import suppress
from contextvars import ContextVar
from pathlib import Path

from . import Result, parse_arguments
from .read_file import TRUNCATION

BASH_STARTED: ContextVar[Callable[[], None] | None] = ContextVar(
    "bash_started", default=None
)

MAX_CHARS = 30_000
_CAPTURE_BYTES = MAX_CHARS * 4
_WINDOWS_LAUNCHER = (
    "import subprocess, sys\n"
    "if sys.stdin.readline():\n"
    "    sys.exit(subprocess.call(sys.argv[1], shell=True, stdin=subprocess.DEVNULL))\n"
)


class BashTool:
    category = "command"

    def __init__(self, work_dir: Path) -> None:
        self._work_dir = work_dir

    @property
    def operation_dir(self) -> Path:
        return self._work_dir

    def name(self) -> str:
        return "bash"

    def description(self) -> str:
        return (
            "运行 shell 命令，返回退出码、标准输出与错误输出。依平台使用 cmd.exe 或 /bin/sh。"
            "读取、查找及搜索优先使用 read_file、glob、grep。"
        )

    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {"command": {"type": "string", "minLength": 1}},
            "required": ["command"],
        }

    async def execute(self, args: str) -> Result:
        command = parse_arguments(args)["command"]
        if not command.strip():
            return Result("命令不能为空", is_error=True)
        proc, close_group = await _start_command(command, self._work_dir)
        if on_start := BASH_STARTED.get():
            on_start()
        assert proc.stdout is not None and proc.stderr is not None
        collected = asyncio.gather(
            _collect(proc.stdout), _collect(proc.stderr), proc.wait()
        )
        try:
            stdout, stderr, code = await asyncio.shield(collected)
        finally:
            close_group()
            if not collected.done():
                await collected
        return Result(_format_output(code, stdout, stderr), exit_code=code)


async def _collect(stream: asyncio.StreamReader) -> tuple[str, bool]:
    kept = bytearray()
    overflow = False
    while data := await stream.read(16_384):
        remaining = _CAPTURE_BYTES - len(kept)
        kept.extend(data[:remaining])
        overflow |= len(data) > remaining

    try:
        text = codecs.getincrementaldecoder("utf-8")().decode(kept, final=not overflow)
    except UnicodeDecodeError:
        encoding = "oem" if os.name == "nt" else "utf-8"
        text = codecs.getincrementaldecoder(encoding)(errors="replace").decode(
            kept, final=not overflow
        )
    return text, overflow


def _format_output(
    code: int, stdout: tuple[str, bool], stderr: tuple[str, bool]
) -> str:
    left, cut_left = stdout
    right, cut_right = stderr
    header = f"exit_code: {code}\nstdout:\n"
    divider = "\nstderr:\n"
    available = MAX_CHARS - len(header) - len(divider)
    if not (cut_left or cut_right) and len(left) + len(right) <= available:
        return header + left + divider + right
    available -= len(TRUNCATION)
    left = left[: available - min(len(right), available // 2)]
    right = right[: available - len(left)]
    return header + left + divider + right + TRUNCATION


async def _start_command(
    command: str, work_dir: Path
) -> tuple[asyncio.subprocess.Process, Callable[[], None]]:
    pipe = asyncio.subprocess.PIPE
    if os.name == "nt":
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _WINDOWS_LAUNCHER,
            command,
            cwd=work_dir,
            stdin=pipe,
            stdout=pipe,
            stderr=pipe,
        )
        assert process.stdin is not None
        try:
            close_group = _windows_process_group(process.pid)
        except OSError:
            process.stdin.close()
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            raise
        process.stdin.write(b"\n")
        process.stdin.close()
        return process, close_group

    process = await asyncio.create_subprocess_shell(
        command,
        cwd=work_dir,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=pipe,
        stderr=pipe,
        start_new_session=True,
    )

    def close_group() -> None:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)

    return process, close_group


def _windows_process_group(pid: int) -> Callable[[], None]:
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]

    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        process = kernel.OpenProcess(0x0101, False, pid)
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not kernel.AssignProcessToJobObject(job, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel.CloseHandle(process)
    except OSError:
        kernel.CloseHandle(job)
        raise

    def close_group() -> None:
        try:
            if not kernel.TerminateJobObject(job, 1):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel.CloseHandle(job)

    return close_group
