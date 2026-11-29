import asyncio

import pytest

from zhisway.llm import Message, StreamEvent, ToolCall
from zhisway.tool import Registry, Result


class EchoTool:
    category = "read"

    def __init__(self, name, properties=None, required=()):
        self._name = name
        self._properties = properties or {}
        self._required = list(required)
        self.calls = []

    def name(self):
        return self._name

    def description(self):
        return "测试工具"

    def parameters(self):
        return {
            "type": "object",
            "properties": self._properties,
            "required": self._required,
        }

    async def execute(self, args):
        self.calls.append(args)
        return Result(args)


def test_registry_contract():
    registry = Registry()
    echo = EchoTool("echo")
    path = EchoTool("path", {"path": {"type": "string"}}, ["path"])
    registry.register(echo)
    registry.register(path)
    assert [item.name for item in registry.definitions()] == ["echo", "path"]
    assert registry.get("echo") is echo
    assert registry.get("absent") is None
    with pytest.raises(ValueError):
        registry.register(echo)

    async def check():
        assert (await registry.execute("echo", "")).content == "{}"
        for name, args in [
            ("absent", "{}"),
            ("path", "[]"),
            ("path", "{"),
            ("path", "{}"),
            ("path", '{"path":2}'),
            ("path", '{"path":null}'),
            ("echo", '{"number":NaN}'),
        ]:
            assert (await registry.execute(name, args)).is_error
        assert path.calls == []

        stopped = asyncio.Event()

        class SlowTool(EchoTool):
            async def execute(self, args):
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()

        registry.register(SlowTool("slow"))
        timeout = await registry.execute("slow", "{}", timeout=0.01)
        assert timeout.is_error and "超时" in timeout.content and stopped.is_set()

    asyncio.run(check())


def test_glob_cancellation_stops_no_match_traversal(tmp_path, monkeypatch):
    import os
    from threading import Event

    from zhisway.tool.glob_tool import matching_files

    (tmp_path / "normal").mkdir()
    (tmp_path / ".git").mkdir()
    (tmp_path / "normal/qinghe.txt").touch()
    (tmp_path / ".git/sensitive.txt").touch()
    scanned = []
    cancelled = Event()
    scandir = os.scandir

    def observe(directory):
        scanned.append(os.fspath(directory))
        if cancel_on_first_entry:
            cancelled.set()
        return scandir(directory)

    with monkeypatch.context() as context:
        context.setattr(os, "scandir", observe)
        cancel_on_first_entry = True
        assert list(matching_files(tmp_path, "**/*.absent", cancelled)) == []
        assert scanned == [str(tmp_path)]
        scanned.clear()
        cancelled.clear()
        cancel_on_first_entry = False
        results = list(matching_files(tmp_path, "**/*.txt", cancelled))
        assert results == [tmp_path / "normal/qinghe.txt"]
        assert str(tmp_path / ".git") not in scanned


def test_replacing_file_copies_posix_permissions_before_replace(tmp_path, monkeypatch):
    import os
    import stat
    from types import SimpleNamespace

    from zhisway.tool import write_file

    target = tmp_path / "script.sh"
    target.write_bytes(b"first")
    if os.name != "nt":
        target.chmod(0o751)
    expected = stat.S_IMODE(target.stat().st_mode)
    changes = []

    def remember_mode(path, mode):
        changes.append((path.parent, mode))
        if os.name != "nt":
            os.chmod(path, mode)

    def replace(staged, path):
        assert changes == [(target.parent, expected)]
        os.replace(staged, path)

    monkeypatch.setattr(
        write_file,
        "os",
        SimpleNamespace(name="posix", chmod=remember_mode, replace=replace),
    )
    assert not _run_tool(
        write_file.WriteFileTool(tmp_path), path=target.name, content="updated"
    ).is_error
    assert target.read_bytes() == b"updated"
    assert stat.S_IMODE(target.stat().st_mode) == expected


def test_registry_cancellation_keeps_committed_file_result(tmp_path, monkeypatch):
    import json
    from threading import Event

    from zhisway.tool import write_file

    gate = Event()
    replace = write_file.os.replace

    async def check():
        replacing = asyncio.Event()
        loop = asyncio.get_running_loop()

        def gated_replace(source, target):
            loop.call_soon_threadsafe(replacing.set)
            assert gate.wait(2)
            replace(source, target)

        monkeypatch.setattr(write_file.os, "replace", gated_replace)
        registry = Registry()
        registry.register(write_file.WriteFileTool(tmp_path))
        task = asyncio.create_task(
            registry.execute(
                "write_file", json.dumps({"path": "new.txt", "content": "青禾"})
            )
        )
        try:
            await asyncio.wait_for(replacing.wait(), 2)
            task.cancel()
            await asyncio.sleep(0)
        finally:
            gate.set()
        result = await asyncio.wait_for(task, 2)
        assert (
            not result.is_error
            and (tmp_path / "new.txt").read_text(encoding="utf-8") == "青禾"
        )

    asyncio.run(check())


def test_default_registry_exposes_six_schemas(tmp_path):
    import json

    from zhisway.tool import new_default_registry

    (tmp_path / "qinghe.txt").write_text("代号=青禾", encoding="utf-8")
    registry = new_default_registry(tmp_path)
    definitions = registry.definitions()
    required_fields = {
        "read_file": ["path"],
        "write_file": ["path", "content"],
        "edit_file": ["path", "old_string", "new_string"],
        "bash": ["command"],
        "glob": ["pattern"],
        "grep": ["pattern"],
    }
    assert [item.name for item in definitions] == list(required_fields)
    for definition in definitions:
        assert registry.get(definition.name).name() == definition.name
        schema = definition.input_schema
        assert schema["required"] == required_fields[definition.name]
        assert all(
            schema["properties"][name]["type"] == "string"
            for name in schema["required"]
        )
    assert all(
        item.input_schema["properties"]["path"]["default"] == "."
        for item in definitions[-2:]
    )
    assert "glob" in definitions[-1].input_schema["properties"]
    result = asyncio.run(
        registry.execute("read_file", json.dumps({"path": "qinghe.txt"}))
    )
    assert result.content.endswith("代号=青禾")


def test_registry_read_only_tools(tmp_path):
    from zhisway.tool import new_default_registry

    registry = new_default_registry(tmp_path)
    assert [definition.name for definition in registry.read_only_definitions()] == [
        "read_file",
        "glob",
        "grep",
    ]
    assert registry.is_read_only("glob")
    assert not registry.is_read_only("write_file")
    assert not registry.is_read_only("absent")


def test_tool_message_defaults():
    assert Message("tool").tool_results == []
    left = Message("assistant")
    right = Message("assistant", "青禾")
    left.tool_calls.append(ToolCall("test", "echo", "{}"))
    assert right.tool_calls == []
    assert StreamEvent().finish_reason is None


def _run_tool(tool, **parameters):
    import json

    registry = Registry()
    registry.register(tool)
    return asyncio.run(
        registry.execute(tool.name(), json.dumps(parameters, ensure_ascii=False))
    )


def test_read_file_numbered_utf8(tmp_path):
    from zhisway.tool.read_file import ReadFileTool

    target = tmp_path / "qinghe.txt"
    target.write_bytes("代号=青禾\r\n第二行".encode())
    tool = ReadFileTool(tmp_path)
    relative = _run_tool(tool, path="qinghe.txt")
    assert relative.content.splitlines() == ["     1\t代号=青禾", "     2\t第二行"]
    assert _run_tool(tool, path=str(target)).content == relative.content
    target.write_bytes(b"")
    assert _run_tool(tool, path="qinghe.txt") == Result("")


def test_read_file_errors_and_limits(tmp_path, monkeypatch):
    from pathlib import Path

    from zhisway.tool.read_file import ReadFileTool

    tool = ReadFileTool(tmp_path)
    target = tmp_path / "qinghe.txt"
    assert _run_tool(tool, path=target.name).is_error
    assert _run_tool(tool, path=".").is_error
    target.write_bytes(b"abc\x00def")
    assert "二进制" in _run_tool(tool, path=target.name).content
    target.write_bytes(b"\xff\n")
    assert "UTF-8" in _run_tool(tool, path=target.name).content
    target.write_bytes(b"x\n" * 2000 + b"\xff\n")
    limited_lines = _run_tool(tool, path=target.name)
    assert not limited_lines.is_error and limited_lines.content.endswith("[truncated]")
    assert len(limited_lines.content.splitlines()) == 2001
    target.write_text("青禾" * 100_000, encoding="utf-8")
    limited_bytes = _run_tool(tool, path=target.name)
    assert not limited_bytes.is_error and limited_bytes.content.endswith("[truncated]")
    assert len(limited_bytes.content.encode()) <= 256 * 1024

    original_open = Path.open

    def deny_path(path, *args, **kwargs):
        if path == target:
            raise PermissionError
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny_path)
    assert "权限" in _run_tool(tool, path=target.name).content


def test_write_file_creates_and_replaces(tmp_path):
    from zhisway.tool.write_file import WriteFileTool

    tool = WriteFileTool(tmp_path)
    target = tmp_path / "notes" / "sub" / "qinghe.txt"
    written = _run_tool(tool, path="notes/sub/qinghe.txt", content="代号=青禾\r\n")
    assert not written.is_error and "15 字节" in written.content
    assert target.read_bytes() == "代号=青禾\r\n".encode()
    assert not _run_tool(tool, path=str(target), content="").is_error
    assert target.read_bytes() == b""
    assert _run_tool(tool, path="notes", content="青禾").is_error


def test_write_file_aborts_before_replace(tmp_path, monkeypatch):
    from threading import Event

    from zhisway.tool import write_file

    target = tmp_path / "qinghe.txt"
    target.write_bytes(b"old")

    def fail_replace(*args):
        raise OSError("failure during replace")

    with monkeypatch.context() as context:
        context.setattr(write_file.os, "replace", fail_replace)
        result = _run_tool(
            write_file.WriteFileTool(tmp_path), path=target.name, content="new"
        )
        assert result.is_error
        assert target.read_bytes() == b"old" and list(tmp_path.iterdir()) == [target]

    async def cancel_staged_write():
        ready = asyncio.Event()
        release = Event()
        loop = asyncio.get_running_loop()

        def hold_before_replace():
            loop.call_soon_threadsafe(ready.set)
            assert release.wait(2)

        writing = asyncio.create_task(
            write_file._write_bytes(target, b"new", check_current=hold_before_replace)
        )
        try:
            await asyncio.wait_for(ready.wait(), 2)
            writing.cancel()
            await asyncio.sleep(0)
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await writing
        assert target.read_bytes() == b"old" and list(tmp_path.iterdir()) == [target]

    asyncio.run(cancel_staged_write())


def test_edit_file_replaces_exactly_one_match(tmp_path):
    from zhisway.tool.edit_file import EditFileTool

    path = tmp_path / "qinghe.txt"
    tool = EditFileTool(tmp_path)
    path.write_bytes("代号=青禾\r\n第二行\r\n".encode())
    result = _run_tool(tool, path=path.name, old_string="青禾", new_string="小麦")
    expected = "代号=小麦\r\n第二行\r\n".encode()
    assert not result.is_error and path.read_bytes() == expected
    missing = _run_tool(tool, path=path.name, old_string="青禾", new_string="不存在")
    invalid = _run_tool(tool, path=path.name, old_string="", new_string="不存在")
    assert missing.is_error and "未找到" in missing.content
    assert invalid.is_error and path.read_bytes() == expected
    assert _run_tool(tool, path="bad\x00path", old_string="x", new_string="y").is_error
    path.write_text("重复 重复", encoding="utf-8")
    duplicate = _run_tool(tool, path=path.name, old_string="重复", new_string="一次")
    assert duplicate.is_error and "2 处" in duplicate.content
    assert not _run_tool(tool, path=path.name, old_string=" ", new_string="").is_error
    assert path.read_text(encoding="utf-8") == "重复重复"


@pytest.mark.parametrize("line_ending", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_edit_file_accepts_multiline_excerpt_from_read_file(tmp_path, line_ending):
    from zhisway.tool.edit_file import EditFileTool
    from zhisway.tool.read_file import ReadFileTool

    path = tmp_path / "qinghe.txt"
    path.write_bytes(
        line_ending.join(["开头", "代号=青禾", "第二行", "末尾", ""]).encode()
    )
    read = _run_tool(ReadFileTool(tmp_path), path=path.name)
    excerpt = "\n".join(
        line.split("\t", 1)[1] for line in read.content.splitlines()[1:3]
    )

    result = _run_tool(
        EditFileTool(tmp_path),
        path=path.name,
        old_string=excerpt,
        new_string="代号=小麦\n新的一行",
    )

    expected = line_ending.join(["开头", "代号=小麦", "新的一行", "末尾", ""]).encode()
    assert not result.is_error and path.read_bytes() == expected


def test_edit_file_counts_multiline_matches_across_line_endings(tmp_path):
    from zhisway.tool.edit_file import EditFileTool

    path = tmp_path / "qinghe.txt"
    original = "代号=青禾\n第二行\n代号=青禾\r\n第二行\r\n".encode()
    path.write_bytes(original)

    result = _run_tool(
        EditFileTool(tmp_path),
        path=path.name,
        old_string="代号=青禾\n第二行",
        new_string="代号=小麦",
    )

    assert result.is_error and "2 处" in result.content
    assert path.read_bytes() == original


def test_edit_file_preserves_changed_target(tmp_path, monkeypatch):
    from zhisway.tool import edit_file

    path = tmp_path / "qinghe.txt"
    path.write_bytes(b"first")
    real_write = edit_file._write_bytes

    async def write_with_external_change(target, data, *, check_current):
        def update_then_check():
            target.write_bytes(b"other")
            check_current()

        await real_write(target, data, check_current=update_then_check)

    monkeypatch.setattr(edit_file, "_write_bytes", write_with_external_change)
    result = _run_tool(
        edit_file.EditFileTool(tmp_path),
        path=path.name,
        old_string="first",
        new_string="third",
    )
    assert result.is_error and "变化" in result.content
    assert path.read_bytes() == b"other" and list(tmp_path.iterdir()) == [path]


def test_edit_file_preserves_symlink(tmp_path):
    from zhisway.tool.edit_file import EditFileTool

    target = tmp_path / "qinghe.txt"
    alias = tmp_path / "alias.txt"
    target.write_text("青禾", encoding="utf-8")
    try:
        alias.symlink_to(target)
    except OSError:
        pytest.skip("系统不允许当前进程创建文件符号链接")
    tool = EditFileTool(tmp_path)
    result = _run_tool(tool, path=alias.name, old_string="青禾", new_string="小麦")
    assert (
        not result.is_error
        and alias.is_symlink()
        and target.read_text(encoding="utf-8") == "小麦"
    )
    target.unlink()
    assert _run_tool(
        tool, path=alias.name, old_string="小麦", new_string="青禾"
    ).is_error
    assert alias.is_symlink() and not target.exists()


def _python_command(*args):
    import os
    import shlex
    import subprocess
    import sys

    argv = [sys.executable, *args]
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def test_bash_captures_output_and_exit_code(tmp_path, monkeypatch):
    from zhisway.tool import bash

    tool = bash.BashTool(tmp_path)
    echo = _run_tool(tool, command="echo Qinghe")
    assert echo.exit_code == 0 and "Qinghe" in echo.content
    script = tmp_path / "exit_seven.py"
    script.write_text(
        "import os, sys\nprint(os.getcwd())\nprint('error', file=sys.stderr)\nraise SystemExit(7)\n"
    )
    failed = _run_tool(tool, command=_python_command(str(script)))
    assert failed.exit_code == 7 and not failed.is_error
    assert "stdout:" in failed.content and "stderr:" in failed.content
    assert str(tmp_path) in failed.content and "error" in failed.content

    async def fail(*args, **kwargs):
        raise OSError

    with monkeypatch.context() as context:
        context.setattr(bash, "_start_command", fail)
        assert _run_tool(tool, command="echo Qinghe").is_error


def test_bash_times_out_and_reaps_children(tmp_path):
    import json
    import os
    import time

    from zhisway.tool.bash import BashTool

    parent = tmp_path / "parent.py"
    parent.write_text(
        "import pathlib, subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])\n"
        "pathlib.Path('child.pid').write_text(str(p.pid))\n"
    )

    async def check():
        registry = Registry()
        registry.register(BashTool(tmp_path))
        start = time.monotonic()
        result = await asyncio.wait_for(
            registry.execute(
                "bash",
                json.dumps({"command": _python_command(str(parent))}),
                timeout=1.5,
            ),
            6,
        )
        assert result.is_error and "超时" in result.content
        assert time.monotonic() - start < 6
        pid = int((tmp_path / "child.pid").read_text())
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            if handle := kernel.OpenProcess(0x00100000, False, pid):
                try:
                    assert kernel.WaitForSingleObject(handle, 1000) == 0
                finally:
                    kernel.CloseHandle(handle)

        active = asyncio.create_task(
            registry.execute(
                "bash", json.dumps({"command": _python_command(str(parent))})
            )
        )
        await asyncio.sleep(0.1)
        active.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(active, 5)

    asyncio.run(check())


def test_bash_bounds_combined_output(tmp_path):
    from zhisway.tool.bash import BashTool

    script = tmp_path / "output.py"
    script.write_text(
        "import sys\nprint('a' * 50000)\nprint('b' * 50000, file=sys.stderr)\n"
    )
    result = _run_tool(BashTool(tmp_path), command=_python_command(str(script)))
    assert result.exit_code == 0 and not result.is_error
    assert len(result.content) <= 30_000 and result.content.endswith("[truncated]")
    assert "aaaa" in result.content and "bbbb" in result.content


def test_glob_lists_sorted_relative_files(tmp_path):
    from zhisway.tool.glob_tool import GlobTool

    for name in (
        "sub/b.py",
        "a.py",
        "sub/c.log",
        *(
            f"{directory}/secret.py"
            for directory in (
                ".git",
                ".venv",
                "node_modules",
                "__pycache__",
                ".tox",
                ".mypy_cache",
            )
        ),
    ):
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    (tmp_path / "folder.py").mkdir()
    tool = GlobTool(tmp_path)
    assert _run_tool(tool, pattern="**/*.py").content.splitlines() == [
        "a.py",
        "sub/b.py",
    ]
    assert _run_tool(tool, pattern="*.py", path="sub").content == "b.py"
    assert _run_tool(tool, pattern="*.py", path=str(tmp_path / "sub")).content == "b.py"


@pytest.mark.parametrize("pattern", ["**/**/*.py", "**/**/**/*.py"])
def test_glob_adjacent_recursive_segments_match_each_path_once(tmp_path, pattern):
    from zhisway.tool.glob_tool import GlobTool

    nested = tmp_path / "notes" / "archive"
    nested.mkdir(parents=True)
    (nested / "sample.py").touch()
    (tmp_path / "main.py").touch()

    result = _run_tool(GlobTool(tmp_path), pattern=pattern)

    assert not result.is_error
    assert result.content.splitlines() == ["main.py", "notes/archive/sample.py"]


@pytest.mark.parametrize("count", [51, 101])
def test_glob_separated_recursive_segments_count_unique_sorted_paths(tmp_path, count):
    from zhisway.tool.glob_tool import GlobTool

    nested = tmp_path / "notes" / "archive"
    nested.mkdir(parents=True)
    for index in reversed(range(count)):
        (nested / f"{index:03d}.py").touch()

    result = _run_tool(GlobTool(tmp_path), pattern="**/*/**/*.py")

    expected = [f"notes/archive/{index:03d}.py" for index in range(min(count, 100))]
    if count > 100:
        expected.append("[truncated]")
    assert not result.is_error
    assert result.content.splitlines() == expected


def test_glob_reports_limits_and_errors(tmp_path):
    from zhisway.tool.glob_tool import GlobTool

    for index in reversed(range(101)):
        (tmp_path / f"{index:03d}.py").touch()
    tool = GlobTool(tmp_path)
    result = _run_tool(tool, pattern="**/*.py")
    assert result.content.splitlines() == [f"{i:03d}.py" for i in range(100)] + [
        "[truncated]"
    ]
    assert _run_tool(tool, pattern="**/*.txt") == Result("无匹配")
    assert _run_tool(tool, pattern="*.py", path="absent").is_error
    assert _run_tool(tool, pattern=str(tmp_path / "*.py")).is_error


def _slow_grep_worker(sender, *args):
    import time

    time.sleep(15)
    sender.close()


def test_grep_matches_lines_and_glob(tmp_path):
    from zhisway.tool.grep_tool import GrepTool

    (tmp_path / "notes").mkdir()
    (tmp_path / "notes/qinghe.txt").write_text("标题\n代号=青禾\n", encoding="utf-8")
    (tmp_path / "skip.py").write_text("代号=青禾", encoding="utf-8")
    (tmp_path / "notes/bin.txt").write_bytes(b"\x00" + "代号=青禾".encode())
    tool = GrepTool(tmp_path)
    matched = _run_tool(tool, pattern="^代号=", glob="*.txt")
    assert matched.content == "notes/qinghe.txt:2:代号=青禾"
    assert (
        _run_tool(tool, pattern="青禾", glob="notes/*.txt").content == matched.content
    )
    assert "正则" in _run_tool(tool, pattern="[").content
    assert _run_tool(tool, pattern="missing").content == "无命中"
    assert _run_tool(tool, pattern="青禾", path="absent").is_error


def test_grep_separated_recursive_segments_scan_each_path_once(tmp_path):
    from zhisway.tool.grep_tool import GrepTool

    nested = tmp_path / "notes" / "archive"
    nested.mkdir(parents=True)
    (nested / "qinghe.txt").write_text("标题\n代号=青禾\n", encoding="utf-8")

    result = _run_tool(GrepTool(tmp_path), pattern="^代号=", glob="**/*/**/*.txt")

    assert result == Result("notes/archive/qinghe.txt:2:代号=青禾")


def test_grep_bounded_scan(tmp_path):
    from zhisway.tool.grep_tool import GrepTool

    file = tmp_path / "qinghe.txt"
    file.write_bytes(
        b"heading\n" + b"x" * (1024 * 1024 + 17) + "\n代号=青禾\n".encode() + b"\xff\n"
    )
    tool = GrepTool(tmp_path)
    after_long_line = _run_tool(tool, pattern="青禾")
    assert "qinghe.txt:3:代号=青禾" in after_long_line.content
    assert "未完整搜索" in after_long_line.content

    file.write_text("青禾\n" * 101, encoding="utf-8")
    bounded = _run_tool(tool, pattern="青禾")
    assert len(bounded.content.splitlines()) == 101
    assert bounded.content.endswith("[truncated]")

    file.write_text("青禾" * 50_000, encoding="utf-8")
    bounded = _run_tool(tool, pattern="青禾")
    assert len(bounded.content.encode()) <= 256 * 1024
    assert bounded.content.endswith("[truncated]")


def test_grep_reaps_worker_on_timeout_and_cancel(tmp_path, monkeypatch):
    import json
    import multiprocessing

    from zhisway.tool import grep_tool

    process_type = type(multiprocessing.get_context("spawn").Process())
    original_close = process_type.close
    exit_codes = []

    def record_close(process):
        exit_codes.append(process.exitcode)
        original_close(process)

    monkeypatch.setattr(process_type, "close", record_close)
    monkeypatch.setattr(grep_tool, "_scan_in_child", _slow_grep_worker)
    registry = Registry()
    registry.register(grep_tool.GrepTool(tmp_path))
    args = json.dumps({"pattern": "青禾"})

    async def check():
        timed = await asyncio.wait_for(registry.execute("grep", args, timeout=0.3), 4)
        assert timed.is_error and "超时" in timed.content and exit_codes[0] is not None
        task = asyncio.create_task(registry.execute("grep", args))
        await asyncio.sleep(0.12)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 4)
        assert exit_codes[1] is not None

    asyncio.run(check())
