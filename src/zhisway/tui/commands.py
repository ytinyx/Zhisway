from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from rich.text import Text

from ..agent import Mode
from ..prompt import EXECUTE_DIRECTIVE

if TYPE_CHECKING:
    from .app import ZhiswayApp


async def _exit(app: ZhiswayApp) -> None:
    await app.action_quit()


async def _plan(app: ZhiswayApp) -> None:
    app.mode = Mode.PLAN
    app._append_log(Text("已进入计划模式（只读工具）", style="dim"))
    app._refresh_status()


async def _do(app: ZhiswayApp) -> None:
    app.mode = Mode.NORMAL
    app._refresh_status()
    app._start_turn(EXECUTE_DIRECTIVE, origin="command")


async def _compact(app: ZhiswayApp) -> None:
    app._start_compact()


async def _resume(app: ZhiswayApp) -> None:
    app._show_sessions()


async def _memory(app: ZhiswayApp) -> None:
    manager = app._memory
    overview = (
        await asyncio.to_thread(manager.display_text) if manager else "暂无长期记忆。"
    )
    app._append_log(Text(overview))


BUILTIN_COMMANDS: dict[str, Callable[[ZhiswayApp], Awaitable[None]]] = {
    "/exit": _exit,
    "/plan": _plan,
    "/do": _do,
    "/compact": _compact,
    "/resume": _resume,
    "/memory": _memory,
}


async def dispatch_command(app: ZhiswayApp, line: str) -> None:
    command, *arguments = line.split(maxsplit=1)
    handler = BUILTIN_COMMANDS.get(command)
    if handler is None:
        choices = "、".join(BUILTIN_COMMANDS)
        app._append_log(Text(f"未知命令。可用命令：{choices}", style="dim"))
    elif arguments:
        app._append_log(Text(f"用法 {command}", style="dim"))
    else:
        await handler(app)
