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
