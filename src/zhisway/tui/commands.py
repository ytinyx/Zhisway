from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

from rich.text import Text

from ..agent import Mode
from ..command.builtins import REVIEW_DIRECTIVE
from ..llm import mask_credentials
from ..prompt import EXECUTE_DIRECTIVE

if TYPE_CHECKING:
    from .app import ZhiswayApp


class TerminalCommands:
    def __init__(self, app: ZhiswayApp) -> None:
        self.app = app

    @property
    def idle(self) -> bool:
        from .app import SessionState

        return self.app.state is SessionState.IDLE

    def output(self, text: str) -> None:
        self.app._append_log(Text(mask_credentials(text, self.app._secrets)))

    async def run(self, name: str, args: str) -> None:
        app = self.app
        match name:
            case "exit":
                await app.action_quit()
            case "plan":
                app.mode = Mode.PLAN
                self.output("已进入计划模式（只读工具）")
                app._refresh_status()
                if args:
                    app._start_turn(args)
            case "do":
                app.mode = Mode.NORMAL
                app._refresh_status()
                app._start_turn(EXECUTE_DIRECTIVE, origin="command")
            case "compact":
                app._start_compact()
            case "resume":
                app._show_sessions()
            case "memory":
                manager = app._memory
                self.output(
                    await asyncio.to_thread(manager.display_text)
                    if manager
                    else "暂无长期记忆。"
                )
            case "review":
                prompt = REVIEW_DIRECTIVE
                if args:
                    prompt += "\n\n额外关注：" + args
                app._start_turn(prompt, origin="command")
            case "status":
                self._status()

    def _status(self) -> None:
        app = self.app
        tools = (
            app._tools.read_only_definitions()
            if app.mode is Mode.PLAN
            else app._tools.definitions()
        )
        usage = app._usage
        fields = (
            ("Mode:", str(app.mode)),
            ("Tokens:", f"{usage.input_tokens:,} in / {usage.output_tokens:,} out"),
            ("Tools:", str(len(tools))),
            ("Memories:", "0"),
            ("Model:", app.provider.model if app.provider else "未选定"),
            ("Directory:", str(app._session.work_dir if app._session else Path.cwd())),
        )
        self.output("\n".join(f"{key:<11} {value}" for key, value in fields))
