from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

from rich.text import Text

from ..agent import Mode
from ..command import CommandError, CommandUsage
from ..command.builtins import REVIEW_DIRECTIVE
from ..command.mcp_prompts import parse_prompt_args
from ..compact.state import SessionContext
from ..llm import mask_credentials
from ..permission import parse_mode
from ..permission.settings import SettingsError
from ..prompt import EXECUTE_DIRECTIVE
from ..session import list_sessions
from ..session.manage import SessionBusy, remove_session
from ..session.writer import archive_path
from ..skills import SkillError
from .dialogs import ConfirmAction, NoteEditor
from .rewind import RewindCommands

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
        if name.startswith("skill:"):
            self._invoke_skill(name.removeprefix("skill:"), args)
            return
        if name.startswith("mcp-prompt:"):
            self._invoke_mcp_prompt(name.removeprefix("mcp-prompt:"), args)
            return
        match name:
            case "markdown-prompt":
                app._start_turn(args, origin="command")
            case "exit":
                await app.action_quit()
            case "hooks":
                await self._manage_hooks(args)
            case "plan":
                await app._set_mode(Mode.PLAN)
                self.output("已进入计划模式（只读工具）")
                if args:
                    app._start_turn(args)
            case "do":
                await app._set_mode(Mode.NORMAL)
                app._start_turn(EXECUTE_DIRECTIVE, origin="command")
            case "compact":
                app._start_compact()
            case "clear":
                await app._new_session()
            case "resume":
                app._show_sessions()
            case "memory":
                await self._memory(args)
            case "review":
                prompt = REVIEW_DIRECTIVE
                if args:
                    prompt += "\n\n额外关注：" + args
                app._start_turn(prompt, origin="command")
            case "status":
                await self._status()
            case "session":
                await self._session(args)
            case "permission":
                await self._permission(args)
            case "mcp":
                self._mcp()
            case "worktree":
                await app._worktrees.run(args)
            case "team":
                await app._teams.run(args)
            case "rewind":
                await RewindCommands(app, self.output).run(args)
            case "skill":
                await self._manage_skills(args)

    async def _manage_skills(self, args: str) -> None:
        service = self.app._skills
        if service is None:
            return
        head, tail = _subcommand(args)
        if head == "reload" and not tail:
            if self.app._mcp_manager is not None:
                await self.app._mcp_manager.refresh_prompts()
            service.reload()
            for issue in service.catalog.issues:
                self.output(f"技能 {issue.name}（{issue.source}）：{issue.message}")
            for issue in self.app._extension_issues:
                self.output(issue)
            self.output("技能清单已重载。")
        elif head == "info" and tail:
            try:
                skill = service.skill(tail)
            except SkillError as error:
                raise CommandError(str(error)) from error
            self.output(
                f"/{skill.name}  {skill.description}\n"
                f"来源 {skill.source} · 模式 {skill.mode} · 背景 {skill.context}\n"
                f"工具 {', '.join(skill.allowed_tools) or '当前工具范围'}"
                + (
                    f"\n模型 {skill.model}"
                    if skill.model and skill.mode == "fork"
                    else ""
                )
                + (
                    "\n模型覆盖仅在 fork 模式下生效。"
                    if skill.model and skill.mode == "inline"
                    else ""
                )
            )
        elif head in {"", "list"} and not tail:
            skills = service.catalog.items()
            if not skills:
                self.output("没有可用技能。")
                return
            width = max(len(skill.name) for skill in skills)
            lines = [f"可用技能（{len(skills)}）"]
            lines.extend(
                f"/{skill.name:<{width}}  {skill.description}" for skill in skills
            )
            lines.append("输入 /<技能名> 调用技能")
            self.output("\n".join(lines))
        else:
            raise CommandUsage

    def _invoke_skill(self, name: str, args: str) -> None:
        service = self.app._skills
        if service is None:
            return
        try:
            skill = service.skill(name)
        except SkillError as error:
            raise CommandError(str(error)) from error
        if skill.mode == "fork":
            marker = f"/{skill.name}" + (f" {args}" if args else "")
            self.app._start_turn(marker, origin="command", skill=skill, skill_args=args)
            return
        if skill.model:
            self.output("技能模型配置只用于 fork，当前使用主会话模型。")
        self.app._start_turn(
            skill.render(args), origin="command", skill=skill, skill_args=args
        )

    def _invoke_mcp_prompt(self, name: str, args: str) -> None:
        manager = self.app._mcp_manager
        definition = self.app._mcp_prompts.get(name)
        if manager is None or definition is None:
            raise CommandError("MCP 提示词不可用，请重载后重试")
        values = parse_prompt_args(definition, args)

        async def prepare() -> str:
            try:
                body = await manager.get_prompt(definition, values)
            except Exception as error:
                self.app._update_prompt_commands()
                raise CommandError(
                    "MCP 提示词获取失败，请检查连接、参数和正文"
                ) from error
            text = f"## MCP 提示词 /{name}\n\n{body}"
            return mask_credentials(text, self.app._secrets)

        self.app._start_turn("/" + name, origin="command", prepare=prepare)

    async def _memory(self, args: str) -> None:
        manager = self.app._memory
        if manager is None:
            self.output("暂无长期记忆。")
            return
        head, tail = _subcommand(args)
        if not head:
            self.output(await asyncio.to_thread(manager.display_text))
        elif head == "list" and tail in {"", "project", "user"}:
            groups = await asyncio.to_thread(manager.list_files)
            lines = [
                f"{scope}: {', '.join(names) or '无笔记'}"
                for scope, names in groups.items()
                if not tail or scope == tail
            ]
            self.output("\n".join(lines) or "该范围没有独立的笔记目录。")
        elif head == "edit":
            if not tail:
                self.output(
                    "\n".join(
                        f"{scope}: {path}"
                        for scope, path in manager.directories().items()
                    )
                )
                return
            try:
                original, body = await asyncio.to_thread(manager.open_note, tail)
            except (OSError, RuntimeError, ValueError) as error:
                raise CommandError(
                    "找不到可编辑的笔记，请使用 /memory list 核对。"
                ) from error

            async def save(result: str | None) -> None:
                if result is None:
                    self.output("已取消编辑。")
                    return
                try:
                    await asyncio.to_thread(manager.save_note, original, result)
                except (OSError, RuntimeError, ValueError):
                    self.output("无法保存笔记，请核对正文、文件版本和目录权限。")
                else:
                    self.output("已保存笔记并更新索引。")

            self.app.push_screen(NoteEditor(original.title, body), save)
        elif head == "add":
            parts = tail.split(maxsplit=2)
            if len(parts) != 3:
                raise CommandUsage
            try:
                await asyncio.to_thread(manager.add_note, *parts)
            except (OSError, RuntimeError, ValueError) as error:
                raise CommandError(
                    "无法添加笔记，请检查类型、短名、正文或同名笔记。"
                ) from error
            self.output("已添加笔记。")
        elif head == "clear" and tail in {"project", "user", "all"}:
            if tail != "all" and tail not in manager.directories():
                raise CommandError("该范围没有独立的笔记目录。")

            async def clear(confirmed: bool) -> None:
                if not confirmed:
                    self.output("已取消清空记忆。")
                    return
                results = await asyncio.to_thread(manager.clear_notes, tail)
                self.output(
                    "\n".join(
                        f"{scope}：{f'已清空 {count} 条' if count is not None else '清理未完成，请核对目录'}"
                        for scope, count in results.items()
                    )
                )

            self.app.push_screen(
                ConfirmAction(f"清空 {tail} 范围内的受管笔记？"), clear
            )
        else:
            raise CommandUsage

    async def _manage_hooks(self, args: str) -> None:
        hooks = self.app._hooks
        action = args.casefold().strip()
        if action not in ("", "trust", "revoke"):
            raise CommandUsage
        if not action:
            self.output(hooks.describe() if hooks is not None else "没有可用钩子。")
            return
        if hooks is None:
            raise CommandError("当前没有可授权的项目钩子。")
        if action == "revoke":
            try:
                await asyncio.to_thread(hooks.trust.revoke, hooks.config)
            except (OSError, TypeError, ValueError) as error:
                raise CommandError(
                    "撤销项目钩子授权失败，请检查本机授权文件。"
                ) from error
            if self.app._runtime is not None:
                await self.app._runtime.hook_state.cancel_tasks(project=True)
                await self.app._runtime.tasks.cancel_where(
                    lambda task: task.origin == "hook:project"
                )
            self.output("已撤销项目钩子授权。")
            return
        if not hooks.project_actions():
            raise CommandError("当前没有需要授权的项目钩子。")
        if not hooks.trust.current(hooks.config):
            raise CommandError("项目钩子配置已改变，请重启后确认。")
        binding = hooks.subagent_binding()
        if "subagent" in hooks.project_actions() and binding is None:
            raise CommandError("项目钩子的目标角色缺失或已改变，请重启后确认。")

        async def trust(confirmed: bool) -> None:
            if not confirmed:
                return
            try:
                if binding != hooks.subagent_binding():
                    raise ValueError("项目角色已改变")
                await asyncio.to_thread(hooks.trust.grant, hooks.config, binding)
            except (OSError, TypeError, ValueError):
                self.output("项目钩子授权失败，请重启后核对当前配置。")
                return
            self.output("已授权当前项目钩子版本。")

        self.app.push_screen(
            ConfirmAction(
                "授权项目钩子？\nShell 将以你的身份在此工作区执行。HTTP 将把所列字段发送至目标。\n\n"
                + hooks.approval_details()
            ),
            trust,
        )

    async def _permission(self, args: str) -> None:
        app = self.app
        engine = app._permission_engine
        head, tail = _subcommand(args)
        if not head:
            self.output(str(app.mode))
        elif head == "mode" and tail:
            mode, valid = parse_mode(tail)
            if not valid:
                raise CommandError(
                    "可用模式为 default、acceptEdits、plan、bypassPermissions。"
                )
            await app._set_mode(mode)
            self.output(f"已切换权限模式为 {mode}。")
        elif head == "rules" and not tail:
            lines = []
            if engine is not None:
                for scope in ("local", "project", "user"):
                    rules = getattr(engine, scope)
                    for effect in ("deny", "ask", "allow"):
                        for rule in getattr(rules, effect):
                            limit = f"({rule.pattern})" if rule.pattern else ""
                            if rule.mcp_server:
                                limit = f"(server={rule.mcp_server})"
                            lines.append(f"{scope}  {effect}  {rule.tool}{limit}")
            self.output("\n".join(lines) or "暂无显式权限规则。")
        elif head in {"add", "reset"}:
            if engine is None or app.mode is Mode.PLAN:
                raise CommandError("当前权限模式或配置下无法编辑本机规则。")
            if head == "add":
                parts = tail.rsplit(maxsplit=1)
                if len(parts) != 2:
                    raise CommandUsage
                rule, effect = parts[0], parts[1].casefold()
                if effect not in {"allow", "deny", "ask"}:
                    raise CommandUsage
                prompt = f"添加项目本机规则 {effect} {rule}？"
            else:
                if tail:
                    raise CommandUsage
                effect, rule = None, ""
                prompt = "清空项目本机的 allow、deny 和 ask 规则？"
            expected = await asyncio.to_thread(engine.local_settings)

            async def change(confirmed: bool) -> None:
                if not confirmed:
                    self.output("已取消权限规则更改。")
                    return
                if app.mode is Mode.PLAN:
                    self.output("计划模式下无法更改本机规则。")
                    return
                try:
                    await asyncio.to_thread(
                        engine.change_local_rules, expected, effect, rule
                    )
                except (OSError, SettingsError) as error:
                    message = (
                        str(error)
                        if isinstance(error, SettingsError)
                        else "无法保存本机权限配置。"
                    )
                    self.output(message)
                else:
                    self.output("已更新项目本机权限规则。")

            app.push_screen(
                ConfirmAction(mask_credentials(prompt, app._secrets)), change
            )
        else:
            raise CommandUsage

    def _mcp(self) -> None:
        manager = self.app._mcp_manager
        statuses = manager.status() if manager else ()
        active = {definition.name for definition in self.app._tools.definitions()}
        self.output(
            "\n".join(
                f"{item.name}  {item.state}  已发现 {item.discovered}  已激活 {len(active.intersection(item.tools))}"
                for item in statuses
            )
            or "未配置 MCP 服务。"
        )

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

    async def _status(self) -> None:
        app = self.app
        tools = (
            app._tools.read_only_definitions()
            if app.mode is Mode.PLAN
            else app._tools.definitions()
        )
        usage = app._usage
        count = await asyncio.to_thread(app._memory.note_count) if app._memory else 0
        fields = (
            ("Mode:", str(app.mode)),
            (
                "Tokens:",
                f"{usage.input_tokens:,} in / {usage.output_tokens:,} out"
                + ("（历史用量不全）" if app._usage_incomplete else ""),
            ),
            ("Tools:", str(len(tools))),
            ("Memories:", str(count)),
            ("Model:", app.provider.model if app.provider else "未选定"),
            (
                "Directory:",
                str(app._session.operation_root if app._session else Path.cwd()),
            ),
        )
        self.output("\n".join(f"{key:<11} {value}" for key, value in fields))
