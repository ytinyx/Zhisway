import asyncio
import hashlib
import os
import shutil
import signal
import sys
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry as SchemaRegistry

from ..skills.parser import MAX_SCRIPT, Skill, SkillError, ToolSpec, _read, parse_skill
from . import Result, parse_arguments
from .bash import _collect, _format_output, _windows_process_group

_MAX_INPUT = 64 * 1024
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
    "    sys.exit(subprocess.call(sys.argv[1:]))\n"
)


class SkillScript:
    category = "command"
    requires_confirmation = True

    def __init__(self, skill: Skill, spec: ToolSpec, work_dir: Path) -> None:
        self.skill = skill
        self.spec = spec
        self.work_dir = work_dir

    def name(self) -> str:
        return self.spec.qualified

    def description(self) -> str:
        return self.spec.description

    def parameters(self) -> dict:
        return self.spec.input_schema

    async def execute(self, args: str) -> Result:
        data = args.encode("utf-8")
        if len(data) > _MAX_INPUT:
            return Result("技能脚本输入超限", is_error=True)
        validator = Draft202012Validator(
            self.spec.input_schema, registry=SchemaRegistry()
        )
        if not validator.is_valid(parse_arguments(args)):
            return Result("技能脚本输入不符合声明的 Schema", is_error=True)
        directory = self.skill.directory
        assert directory is not None
        try:
            current = parse_skill(directory, self.skill.source)
            source = _read(self.spec.script, MAX_SCRIPT)
        except (OSError, ValueError):
            return Result("已确认的技能脚本无法重新验证", is_error=True)
        if (
            current.version != self.skill.version
            or hashlib.sha256(source).hexdigest() != self.spec.digest
        ):
            return Result("已确认的技能脚本版本已变化，请重载后重试", is_error=True)
        with TemporaryDirectory(prefix="zhisway-skill-") as scratch:
            entry = Path(scratch) / self.spec.script.name
            entry.write_bytes(source)
            argv = _runner(entry) + self.spec.command[1:]
            return await _run(argv, data, self.work_dir)


def validate_schema(schema: dict) -> None:
    def nodes(value):
        if isinstance(value, dict):
            yield value
            for item in value.values():
                yield from nodes(item)
        elif isinstance(value, list):
            for item in value:
                yield from nodes(item)

    try:
        Draft202012Validator.check_schema(schema)
        for node in nodes(schema):
            for key in ("$ref", "$dynamicRef"):
                reference = node.get(key)
                if isinstance(reference, str) and not reference.startswith("#"):
                    raise SkillError("技能工具 Schema 只允许本地引用")
    except (SchemaError, RecursionError) as error:
        raise SkillError("技能工具 Schema 无效") from error


def _runner(entry: Path) -> tuple[str, ...]:
    suffix = entry.suffix.casefold()
    if suffix == ".py":
        return sys.executable, "-I", "-B", str(entry)
    if suffix == ".sh":
        if os.name != "nt":
            return "/bin/sh", str(entry)
        if git := shutil.which("git.exe"):
            distribution = Path(git).resolve().parent.parent
            if distribution.name.casefold() in {"mingw32", "mingw64", "clangarm64"}:
                distribution = distribution.parent
            shell = distribution / "bin/sh.exe"
            if shell.is_file():
                return str(shell), entry.as_posix()
    if suffix == ".ps1" and os.name == "nt":
        root = Path(os.environ.get("SystemRoot", "C:/Windows"))
        interpreter = root / "System32/WindowsPowerShell/v1.0/powershell.exe"
        return str(interpreter), "-NoProfile", "-NonInteractive", "-File", str(entry)
    raise OSError("当前系统没有此技能脚本运行器")


async def _run(argv: tuple[str, ...], data: bytes, work_dir: Path) -> Result:
    windows = os.name == "nt"
    if windows:
        argv = (sys.executable, "-I", "-c", _WIN_GATE, *argv)
    pipe = asyncio.subprocess.PIPE
    env = {
        name: value for name, value in os.environ.items() if name.upper() in _ENV_NAMES
    }
    env["PYTHONIOENCODING"] = "utf-8"
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=pipe,
        stdout=pipe,
        stderr=pipe,
        cwd=work_dir,
        env=env,
        start_new_session=not windows,
    )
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
            await proc.wait()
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
        stdout, stderr, code, _ = await asyncio.shield(collected)
    finally:
        close_group()
        if not collected.done():
            await collected
    return Result(
        _format_output(code, stdout, stderr), is_error=code != 0, exit_code=code
    )
