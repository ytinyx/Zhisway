from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

from rich.text import Text

from ..agent import Mode
from ..command import CommandError, CommandUsage
from ..command.builtins import REVIEW_DIRECTIVE
from ..compact.state import SessionContext
from ..llm import mask_credentials
from ..prompt import EXECUTE_DIRECTIVE
from ..session import list_sessions
from ..session.manage import SessionBusy, remove_session
from ..session.writer import archive_path
from .dialogs import ConfirmAction

if TYPE_CHECKING:
    from .app import ZhiswayApp


def _subcommand(args: str) -> tuple[str, str]:
    parts = args.split(maxsplit=1)
    return (parts[0].casefold() if parts else "", parts[1] if len(parts) == 2 else "")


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
            case "clear":
                await app._new_session()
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
            case "session":
                await self._session(args)

    async def _session(self, args: str) -> None:
        active = self.app._session
        if active is None:
            raise CommandError("当前会话没有可用的存档目录。")
        head, tail = _subcommand(args)
        if not head:
            path = archive_path(active)
            self.output(
                f"Session: {active.session_id}\nPath:    {path}\n"
                f"消息数   {len(self.app.conv.messages())}"
            )
        elif head == "list" and not tail:
            archived = await asyncio.to_thread(list_sessions, active.work_dir)
            self.output(
                "\n".join(
                    f"{item.session_id}  {item.title}  {item.model or '模型未记录'}"
                    for item in archived
                )
                or "暂无可恢复的会话。"
            )
        elif head == "new" and not tail:
            await self.app._new_session()
        elif head == "resume" and tail:
            archived = await asyncio.to_thread(list_sessions, active.work_dir)
            info = next((item for item in archived if item.session_id == tail), None)
            if info is None:
                raise CommandError("找不到指定会话。输入 /session list 查看完整 ID。")
            self.app._choose_session(info)
        elif head == "delete" and tail:
            self._confirm_delete(active, tail)
        else:
            raise CommandUsage

    def _confirm_delete(self, active: SessionContext, session_id: str) -> None:
        app = self.app
        if session_id == active.session_id:
            raise CommandError("当前会话不能删除。")
        try:
            target = SessionContext.open(active.work_dir, session_id)
        except (OSError, ValueError) as error:
            raise CommandError("找不到可删除的会话。") from error

        async def after_confirmation(confirmed: bool) -> None:
            if not confirmed:
                self.output("已取消删除。")
                return
            if not self.idle or app._session == target:
                self.output("当前状态无法删除该会话。")
                return
            try:
                removed = await asyncio.to_thread(remove_session, target)
            except SessionBusy as error:
                self.output(str(error))
            except (OSError, RuntimeError, ValueError):
                self.output("无法删除会话，请检查存档和目录权限。")
            else:
                self.output(
                    "已删除会话。" if removed else "已移出会话列表，文件清理待完成。"
                )

        app.push_screen(
            ConfirmAction(f"删除会话 {session_id}？将移除存档、工具记录和检查点。"),
            after_confirmation,
        )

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
            (
                "Tokens:",
                f"{usage.input_tokens:,} in / {usage.output_tokens:,} out"
                + ("（历史用量不全）" if app._usage_incomplete else ""),
            ),
            ("Tools:", str(len(tools))),
            ("Memories:", "0"),
            ("Model:", app.provider.model if app.provider else "未选定"),
            ("Directory:", str(app._session.work_dir if app._session else Path.cwd())),
        )
        self.output("\n".join(f"{key:<11} {value}" for key, value in fields))
