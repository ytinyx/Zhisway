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
