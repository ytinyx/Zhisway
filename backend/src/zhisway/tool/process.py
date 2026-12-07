import asyncio
import os
import signal
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from .bash import _collect, _windows_process_group

_ENV_NAMES = {
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "TMPDIR",
    "LANG",
}
_WIN_GATE = (
    "import os, subprocess, sys\n"
    "if os.read(0, 1):\n"
    "    args = sys.argv[1:]\n"
    "    sys.exit(subprocess.call(args[1], shell=True) if args[0] == '--shell' else subprocess.call(args))\n"
)


async def run_process(
    argv: tuple[str, ...],
    data: bytes,
    work_dir: Path,
    *,
    on_start: Callable[[], None] | None = None,
) -> tuple[int, tuple[str, bool], tuple[str, bool]]:
    windows = os.name == "nt"
    if windows:
        # A Windows virtualenv executable can start its base Python before it
        # joins the job. Start the gate directly so its children inherit the job.
        argv = (sys._base_executable, "-I", "-c", _WIN_GATE, *argv)
    pipe = asyncio.subprocess.PIPE
    env = {key: value for key, value in os.environ.items() if key.upper() in _ENV_NAMES}
    env["PYTHONIOENCODING"] = "utf-8"
    start = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *argv,
            stdin=pipe,
            stdout=pipe,
            stderr=pipe,
            cwd=work_dir,
            env=env,
            start_new_session=not windows,
        )
    )
    try:
        proc = await asyncio.shield(start)
    except asyncio.CancelledError:
        proc = await start
        if proc.stdin:
            proc.stdin.close()
        if not windows:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
        else:
            with suppress(ProcessLookupError):
                proc.kill()
        await proc.communicate()
        if not windows and on_start is not None:
            on_start()
        raise
    assert (
        proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    )
    if windows:
        try:
            close_group = _windows_process_group(proc.pid)
        except OSError:
            proc.stdin.close()
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.communicate()
            raise
        proc.stdin.write(b"\n")
    else:

        def close_group() -> None:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)

    async def send() -> None:
        try:
            proc.stdin.write(data)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()

    collected = asyncio.gather(
        _collect(proc.stdout), _collect(proc.stderr), proc.wait(), send()
    )
    try:
        if on_start is not None:
            on_start()
        stdout, stderr, code, _ = await asyncio.shield(collected)
    finally:
        close_group()
        if not collected.done():
            await collected
    return code, stdout, stderr


async def run_shell(command: str, data: bytes, root: Path) -> tuple[int, str, str]:
    argv = ("--shell", command) if os.name == "nt" else ("/bin/sh", "-c", command)
    code, stdout, stderr = await run_process(argv, data, root)
    return code, stdout[0], stderr[0]
