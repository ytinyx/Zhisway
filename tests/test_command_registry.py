import asyncio

import pytest

from zhisway import command


async def record(ui, args):
    ui.output(args)


class UI:
    idle = False

    def __init__(self):
        self.messages = []

    def output(self, text):
        self.messages.append(text)


def test_names_aliases_and_hidden_entries_share_registry():
    registry = command.CommandRegistry()
    registry.register(
        command.Command("status", "状态", command.Kind.LOCAL, record, ("s",))
    )
    registry.register(command.Command("session", "会话", command.Kind.LOCAL, record))
    registry.register(
        command.Command("secret", "隐藏", command.Kind.LOCAL, record, hidden=True)
    )

    assert registry.lookup("/S").name == "status"
    assert registry.lookup("secret").hidden
    assert tuple(item.name for item in registry.visible()) == ("session", "status")
    assert tuple(item.name for item in registry.complete("/S")) == ("session", "status")


def test_rejected_registration_cannot_leave_partial_keys():
    registry = command.CommandRegistry()
    registry.register(
        command.Command("status", "状态", command.Kind.LOCAL, record, ("s",))
    )
    with pytest.raises(ValueError, match=r"\bs\b"):
        registry.register(
            command.Command("start", "启动", command.Kind.LOCAL, record, ("go", "s"))
        )

    assert registry.lookup("start") is None
    assert registry.lookup("go") is None
    with pytest.raises(ValueError, match="repeat"):
        registry.register(
            command.Command("repeat", "重复", command.Kind.LOCAL, record, ("repeat",))
        )


def test_dispatch_enforces_the_resolved_action():
    async def scenario():
        registry = command.CommandRegistry()
        registry.register(
            command.Command(
                "session",
                "会话",
                lambda args: command.Kind.LOCAL if args == "list" else command.Kind.UI,
                record,
                usage="/session [list | new]",
            )
        )
        ui = UI()

        assert await command.dispatch(registry, ui, "  /SESSION    list  ")
        assert ui.messages == ["list"]
        assert await command.dispatch(registry, ui, "/session new")
        assert "等待" in ui.messages[-1]
        assert "new" not in ui.messages
        assert not await command.dispatch(registry, ui, "普通  输入")
        assert not await command.dispatch(registry, ui, " \n ")
        assert await command.dispatch(registry, ui, "/missing")
        assert "/help" in ui.messages[-1]

    asyncio.run(scenario())


def test_parser_preserves_argument_content_and_distinguishes_bare_slash():
    parsed = command.parse_command("  /Review\t保存  大小写\n和换行  ")
    assert (parsed.name, parsed.args) == ("review", "保存  大小写\n和换行")
    assert command.parse_command("/").name == ""
    assert command.parse_command("路径 /foo") is None


def test_only_one_slash_is_a_command_prefix():
    async def scenario():
        registry = command.CommandRegistry()
        registry.register(command.Command("status", "状态", command.Kind.LOCAL, record))
        ui = UI()

        assert await command.dispatch(registry, ui, "//status")
        assert "未知命令" in ui.messages[-1]

    asyncio.run(scenario())
