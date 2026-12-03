import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from enum import Enum
from hashlib import sha256
from pathlib import Path
from time import monotonic
from typing import ClassVar

from rich.console import RenderableType
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.driver import Driver
from textual.message import Message
from textual.timer import Timer
from textual.widgets import OptionList, RichLog, Static, TextArea

from .. import __version__
from ..agent import Agent, ApprovalRequest, Mode
from ..agent.runtime import ExtractionScheduler, SessionRuntime
from ..command import Command, CommandRegistry, dispatch, parse_command
from ..command.builtins import register_builtins
from ..command.markdown import discover_markdown
from ..command.mcp_prompts import command_name, prompt_command
from ..command.skills import dynamic_commands, management_command
from ..compact.state import SessionContext
from ..config import (
    ProviderConfig,
    TeamConfig,
    WorktreeConfig,
    effective_context_window,
)
from ..conversation import Conversation
from ..hooks.engine import HookEngine, HookScope
from ..hooks.events import Event as HookEvent
from ..hooks.models import HookRule
from ..llm import Provider, Usage, mask_credentials
from ..llm.call_log import ModelCallLog
from ..mcp.manager import Manager as McpManager
from ..mcp.prompts import PromptInfo
from ..memory import MemoryManager
from ..permission import Outcome
from ..permission.engine import Engine
from ..prompt import render_banner
from ..session import (
    Origin,
    SessionInfo,
    SessionWriter,
    cleanup_sessions,
    list_sessions,
)
from ..skills import Skill
from ..skills.service import SkillService
from ..subagent.catalog import Catalog
from ..subagent.runner import ChildRunner
from ..subagent.tasks import TaskRun
from ..tool import Registry, Result
from ..tool.agent_tool import register_subagent_tools
from ..tool.file_history import FileHistory, HistoryError
from .commands import TerminalCommands
from .complete import CompletionMenu
from .dialogs import ConfirmAction, NoteEditor
from .resume import ResumeError, ResumePicker, prepare_resume
from .select import provider_at, provider_options
from .stream import (
    _agent,
    _consume_agent_events,
    _consume_compact,
    _refresh_streaming,
    _tick,
)
from .teams import TeamCommands
from .view import (
    NoAltScreenDriver,
    approval_text,
    render_markdown,
    statusbar,
    tool_line,
    tool_result_summary,
    user_block,
)
from .worktrees import WorktreeCommands


class SessionState(Enum):
    SELECTING = "selecting"
    IDLE = "idle"
    STREAMING = "streaming"
    RESUMING = "resuming"
    MAINTENANCE = "maintenance"
    SUBMITTING = "submitting"


class ChatInput(TextArea):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter", "submit", "提交", priority=True),
        Binding("shift+enter,ctrl+j", "newline", "换行", priority=True),
        Binding("up", "navigate_completion(-1)", show=False, priority=True),
        Binding("down", "navigate_completion(1)", show=False, priority=True),
        Binding("tab", "fill_completion", show=False, priority=True),
    ]

    def __init__(self, registry: CommandRegistry, **kwargs) -> None:
        super().__init__(**kwargs)
        self.registry = registry

    def _menu(self) -> CompletionMenu:
        return self.screen.query_one("#completion", CompletionMenu)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in ("navigate_completion", "fill_completion"):
            return self.has_focus and bool(self._menu().display)
        return super().check_action(action, parameters)

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if event.text_area is self and self.has_focus:
            self._menu().sync(self.text)

    def on_blur(self) -> None:
        self._menu().dismiss(self.text)

    def action_navigate_completion(self, delta: int) -> None:
        self._menu().move(delta)

    def action_fill_completion(self) -> None:
        menu = self._menu()
        selected = menu.selected()
        if selected:
            self.load_text(selected)
            self.move_cursor((0, len(selected)))
        menu.dismiss(self.text)

    class Submitted(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    def action_submit(self) -> None:
        menu = self._menu()
        text = self.text
        if menu.display:
            exact = self.registry.lookup(text)
            if menu.moved or (exact is None and text != "/"):
                text = menu.selected() or text
            menu.dismiss(self.text)
        self.post_message(self.Submitted(text))

    def action_newline(self) -> None:
        start, end = self.selection
        self.replace("\n", start, end, maintain_selection_offset=False)


class ApprovalOptions(OptionList):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("1", "choose(0)", show=False, priority=True),
        Binding("2", "choose(1)", show=False, priority=True),
        Binding("3", "choose(2)", show=False, priority=True),
    ]

    def action_choose(self, index: int) -> None:
        self.highlighted = index
        self.action_select()


class ZhiswayApp(App[None]):
    TITLE = "Zhisway"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+c", "interrupt_or_quit", "取消或退出", priority=True),
        Binding(
            "escape",
            "cancel_or_dismiss_completion",
            "取消／子任务转后台",
            priority=True,
        ),
        Binding("shift+tab", "cycle_mode", "切换权限模式", priority=True),
    ]
    CSS = """
    Screen {
        layout: vertical;
    }
    #providers {
        height: auto;
        max-height: 100%;
        margin: 1 1;
    }
    #chat {
        width: 100%;
        height: 1fr;
    }
    #log {
        width: 100%;
        height: 1fr;
        padding: 0 1;
    }
    #streaming-area {
        height: auto;
        max-height: 40%;
        padding: 0 1;
        display: none;
    }
    #streaming {
        width: 100%;
        height: auto;
    }
    #approval {
        height: auto;
        display: none;
        padding: 0 1;
        border: round $primary;
    }
    #approval-options {
        height: 3;
    }
    #approval-detail {
        height: auto;
        max-height: 8;
    }
    #approval-text {
        height: auto;
    }
    #composer {
        width: 100%;
        height: 4;
        border: round $primary;
    }
    #input-prompt {
        width: 3;
        height: 1;
        padding-left: 1;
    }
    #input {
        width: 1fr;
        height: 1fr;
        border: none;
        padding: 0;
    }
    #statusbar {
        height: auto;
        padding: 0 1;
        color: $text-muted;
    }
    """

    def __init__(
        self,
        providers: list[ProviderConfig],
        registry: Registry | None = None,
        *,
        driver_class: type[Driver] | None = None,
        call_log: ModelCallLog | None = None,
        permission_engine: Engine | None = None,
        session: SessionContext | None = None,
        instructions: str = "",
        memory: MemoryManager | None = None,
        mcp_manager: McpManager | None = None,
        skills: SkillService | None = None,
        hooks: HookEngine | None = None,
        catalog: Catalog | None = None,
        subagent_background: bool = True,
        worktree_config: WorktreeConfig | None = None,
        initial_worktree: Path | None = None,
        team_config: TeamConfig | None = None,
    ) -> None:
        super().__init__(driver_class=driver_class)
        self._session = session
        self.providers = providers
        self._provider_index = 0
        self._tools = registry if registry is not None else Registry()
        self._commands = CommandRegistry()
        self._skills = skills
        self._hooks = hooks
        self._catalog = catalog
        self._subagent_background = subagent_background
        self._foreground_task: TaskRun | None = None
        self._queued_approvals: deque[ApprovalRequest] = deque()
        if catalog is not None:
            register_subagent_tools(self._tools)
            if hooks is not None:
                hooks.bind_subagents(self._start_hook_task, self._role_binding)
        self._mcp_manager = mcp_manager
        self._mcp_definitions: tuple[PromptInfo, ...] = ()
        self._mcp_prompts: dict[str, PromptInfo] = {}
        self._markdown_commands: tuple[Command, ...] = ()
        self._markdown_issues: tuple[str, ...] = ()
        self._extension_issues: tuple[str, ...] = ()
        if skills is None:
            register_builtins(self._commands)
        else:
            register_builtins(self._commands, include_review=False)
            self._commands.register(management_command())
            skills.on_reload = self._publish_skills
            skills.reload(self._commands.keys())
        self._command_ui = TerminalCommands(self)
        self._secrets = tuple(provider.api_key for provider in providers)
        self._call_log = call_log
        self.state = SessionState.SELECTING if len(providers) > 1 else SessionState.IDLE
        self.provider: Provider | None = None
        self.conv = Conversation()
        self.turn_start = 0.0
        self.cur_reply = ""
        self._compact_activity = ""
        self._permission_engine = permission_engine
        self._worktrees = WorktreeCommands(self, worktree_config, initial_worktree)
        self._teams = TeamCommands(self, team_config)
        self._runtime: SessionRuntime | None = None
        self._instructions = instructions
        self._memory = memory
        self._scheduler = ExtractionScheduler()
        self._scan_task: asyncio.Task[None] | None = None
        self._resume_task: asyncio.Task[None] | None = None
        self._maintenance_task: asyncio.Task[None] | None = None
        self._resume_cancel: asyncio.Event | None = None
        self._cleanup_task: asyncio.Task[int] | None = None
        self._closing_task: asyncio.Task[str | None] | None = None
        self.mode = (
            permission_engine.start_mode
            if permission_engine is not None
            else Mode.NORMAL
        )
        self._approval: ApprovalRequest | None = None
        self._cur_tools: list[tuple[str, str]] = []
        self._turn_cancel: asyncio.Event | None = None
        self._iteration = 0
        self._usage = Usage()
        self._usage_incomplete = False
        self._spinner_index = 0
        self._stream_task: asyncio.Task[None] | None = None
        self._timer: Timer | None = None

    def compose(self) -> ComposeResult:
        if self.state is SessionState.SELECTING:
            yield provider_options(self.providers)
        with Vertical(id="chat"):
            yield RichLog(id="log", min_width=1, wrap=True, auto_scroll=False)
            yield ResumePicker()
            with VerticalScroll(id="streaming-area"):
                yield Static(id="streaming", markup=False)
            with Vertical(id="approval"):
                with VerticalScroll(id="approval-detail"):
                    yield Static(id="approval-text", markup=False)
                yield ApprovalOptions(
                    "1 允许本次",
                    "2 永久允许",
                    "3 拒绝本次",
                    id="approval-options",
                    markup=False,
                )
            with Horizontal(id="composer"):
                yield Static("❯", id="input-prompt", markup=False)
                yield ChatInput(
                    self._commands,
                    id="input",
                    placeholder="输入问题 · Shift+Enter 换行",
                )
            yield CompletionMenu(self._commands)
            yield Static(id="statusbar", markup=False)

    async def on_mount(self) -> None:
        if self._session is not None:
            await self._worktrees.open(self._session)
            await self._teams.open()
            self._cleanup_task = asyncio.create_task(
                asyncio.to_thread(cleanup_sessions, self._session.work_dir)
            )
        banner = render_banner(__version__, str(Path.cwd()))
        self.query_one("#log", RichLog).write(Text(banner))
        if self._skills is not None:
            for issue in self._skills.catalog.issues:
                self._command_ui.output(
                    f"技能 {issue.name}（{issue.source}）：{issue.message}"
                )
        for issue in self._extension_issues:
            self._command_ui.output(issue)
        if self._mcp_manager is not None:
            self.set_interval(1, self._update_prompt_commands)
        if self.state is SessionState.SELECTING:
            self.query_one("#chat").display = False
            self.query_one("#providers", OptionList).focus()
        else:
            await self._select_provider(0)

    async def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        if event.option_list.id == "approval-options":
            choices = (Outcome.ALLOW_ONCE, Outcome.ALLOW_FOREVER, Outcome.DENY_ONCE)
            if self._approval is not None and not self._approval.respond.done():
                if event.option_index != 1 or self._approval.allow_forever:
                    self._approval.respond.set_result(choices[event.option_index])
                else:
                    return
                self._hide_approval()
            return
        if self.state is SessionState.SELECTING:
            await self._select_provider(event.option_index)

    def on_resume_picker_selected(self, event: ResumePicker.Selected) -> None:
        if self.state is SessionState.RESUMING and self._resume_task is None:
            self._choose_session(event.info)

    async def _select_provider(self, index: int) -> None:
        self._provider_index = index
        self.provider = provider_at(self.providers, index, call_log=self._call_log)
        if self._session is not None:
            try:
                writer = SessionWriter.open(self._session, secrets=self._secrets)
            except (OSError, RuntimeError, ValueError):
                writer = None
            self._runtime = SessionRuntime(
                self._session,
                effective_context_window(self.providers[index]),
                writer=writer,
                instructions=self._instructions,
                memory=self._memory,
                scheduler=self._scheduler,
            )
            self._runtime.tasks.enabled = self._subagent_background
            await self._worktrees.start_initial(self._runtime)
            if writer is None:
                self._append_log(
                    Text("会话存档不可用，本次对话将继续保存在内存中。", style="dim")
                )
            else:
                try:
                    history = FileHistory(self._session)
                    if history.pointer.exists():
                        await asyncio.to_thread(history.settle)
                except HistoryError as error:
                    self._command_ui.output(str(error))
                except (OSError, RuntimeError, ValueError):
                    self._command_ui.output(
                        "存在尚未解决的文件事务，使用 /rewind retry 重试。"
                    )
        if self._runtime is not None:
            await self._session_hook(HookEvent.SESSION_START, self._runtime)
        if self.state is SessionState.SELECTING:
            await self.query_one("#providers", OptionList).remove()
        self.state = SessionState.IDLE
        self.query_one("#chat").display = True
        self._refresh_status()
        self.query_one("#input", TextArea).focus()

    async def on_chat_input_submitted(self, event: ChatInput.Submitted) -> None:
        await self.submit(event.text)

    async def submit(self, text: str) -> None:
        self._update_prompt_commands()
        if (
            not text.strip()
            or self.state in (SessionState.SELECTING, SessionState.SUBMITTING)
            or isinstance(self.screen, (ConfirmAction, NoteEditor))
        ):
            return
        parsed = parse_command(text)
        composer = self.query_one("#input", ChatInput)
        if parsed is None and self._teams.preempt(text):
            composer.clear()
            return
        if self.state is not SessionState.IDLE:
            if parsed is None:
                return
            if composer.text == text:
                composer.clear()
            if parsed.name == "resume":
                reason = "当前操作进行中"
                if self._approval:
                    reason = "正在等待工具审批"
                    self.query_one("#approval-options").focus()
                elif self.state is SessionState.RESUMING:
                    reason = "正在恢复会话"
                self._append_log(Text(f"{reason}，请稍后恢复会话。", style="dim"))
                return
            await dispatch(self._commands, self._command_ui, text)
            return
        if (
            parsed is None
            and self._hooks is not None
            and self._runtime is not None
            and self._hooks.rules[HookEvent.USER_PROMPT_SUBMIT]
        ):
            if self._runtime.rewind_pending:
                self._command_ui.output("回退状态待结算，请先运行 /rewind retry。")
                return
            self.state = SessionState.SUBMITTING
            self._turn_cancel = asyncio.Event()
            composer.read_only = True
            self._stream_task = asyncio.create_task(
                self._check_submission(text, composer, self._runtime, self._turn_cancel)
            )
            return
        composer.clear()
        if not await dispatch(self._commands, self._command_ui, text):
            self._start_turn(text)

    async def _check_submission(
        self,
        text: str,
        composer: ChatInput,
        runtime: SessionRuntime,
        cancel: asyncio.Event,
    ) -> None:
        assert self._hooks is not None
        state = runtime.hook_state
        scope = HookScope()
        pending = asyncio.create_task(
            self._hooks.dispatch(
                HookEvent.USER_PROMPT_SUBMIT,
                state,
                scope,
                runtime.session.session_id,
                str(self.mode),
                prompt=text,
            )
        )
        stopping = asyncio.create_task(cancel.wait())
        reason = None
        notes = ()
        try:
            await asyncio.wait((pending, stopping), return_when=asyncio.FIRST_COMPLETED)
            if not cancel.is_set():
                reason = pending.result()
                notes = tuple(scope.pending)
        finally:
            for task in (pending, stopping):
                if not task.done():
                    task.cancel()
            await asyncio.gather(pending, stopping, return_exceptions=True)
            if cancel.is_set():
                await state.cancel_tasks(scope=scope)
            scope.close()
            composer.read_only = False
            composer.focus()
            self.state = SessionState.IDLE
            self._turn_cancel = None
            self._stream_task = None
        if cancel.is_set():
            self._command_ui.output("已取消提交。")
            return
        if reason:
            self._command_ui.output(reason)
            return
        composer.clear()
        self._start_turn(text, submission_notes=notes)

    def _publish_skills(self) -> None:
        catalog = self._skills.catalog if self._skills is not None else None
        if catalog is not None:
            self._markdown_commands, self._markdown_issues = discover_markdown(
                catalog.work_dir, catalog.user_home
            )
        self._update_prompt_commands(force=True)

    def _update_prompt_commands(self, *, force: bool = False) -> None:
        manager = self._mcp_manager
        in_worktree = self._session is not None and bool(self._session.checkout_id)
        definitions = (
            manager.prompts() if manager is not None and not in_worktree else ()
        )
        if not force and definitions == self._mcp_definitions:
            return
        groups: dict[str, list[PromptInfo]] = {}
        issues = list(self._markdown_issues)
        for info in definitions:
            name = command_name(info)
            if not name:
                issues.append(f"MCP {info.server} 提示词名称或参数无效")
                continue
            groups.setdefault(name, []).append(info)
        keys = set(self._commands.keys(excluding="extensions"))
        commands = (
            list(dynamic_commands(self._skills.catalog.items())) if self._skills else []
        )
        keys.update(command.name for command in commands)
        for command in self._markdown_commands:
            candidates = {command.name, *command.aliases}
            if keys & candidates or len(candidates) != 1 + len(command.aliases):
                issues.append(f"Markdown 命令 /{command.name} 名称或别名冲突")
            else:
                commands.append(command)
                keys.update(candidates)
        mapping = {}
        for name, group in sorted(groups.items()):
            if len(group) != 1 or name in keys:
                issues.append(f"MCP 命令 /{name} 名称冲突")
            else:
                mapping[name] = group[0]
                commands.append(prompt_command(name, group[0]))
        self._commands.replace("extensions", commands)
        self._mcp_definitions, self._mcp_prompts = definitions, mapping
        self._extension_issues = tuple(issues)

    def _start_turn(
        self,
        text: str,
        *,
        origin: Origin = "user",
        skill: Skill | None = None,
        skill_args: str | None = None,
        prepare: Callable[[], Awaitable[str]] | None = None,
        submission_notes: tuple[tuple[int, str], ...] = (),
    ) -> None:
        if self._runtime is not None and self._runtime.rewind_pending:
            self._command_ui.output("回退状态待结算，请先运行 /rewind retry。")
            return
        self._begin_streaming()
        self._append_log(user_block(text))
        self._stream_task = asyncio.create_task(
            _consume_agent_events(
                self,
                text,
                origin,
                skill,
                skill_args,
                prepare,
                submission_notes=submission_notes,
            )
        )

    def _show_sessions(self) -> None:
        if self._session is None:
            self._append_log(Text("暂无可恢复的会话。", style="dim"))
            return
        self.state = SessionState.RESUMING
        self._scan_task = asyncio.create_task(
            self._scan_sessions(self._session.work_dir)
        )

    async def _scan_sessions(self, work_dir: Path) -> None:
        try:
            sessions = await asyncio.to_thread(list_sessions, work_dir)
            if not sessions:
                self._end_picker()
                self._append_log(Text("暂无可恢复的会话。", style="dim"))
                return
            self.query_one("#composer").display = False
            self.query_one(ResumePicker).show_items(sessions)
        except (OSError, RuntimeError):
            self._end_picker()
            self._append_log(Text("无法读取会话列表。", style="dim"))
        finally:
            if self._scan_task is asyncio.current_task():
                self._scan_task = None

    def _cancel_scan(self) -> None:
        if self._scan_task is not None:
            # Only the observer is cancelled. The thread finishes its read without
            # holding a writer or publishing its results into a later picker.
            self._scan_task.cancel()
            self._scan_task = None

    def _end_picker(self) -> None:
        self.query_one(ResumePicker).display = False
        self.query_one("#composer").display = True
        self.query_one("#input", ChatInput).focus()
        self.state = SessionState.IDLE

    def _choose_session(self, info: SessionInfo) -> None:
        if self._session and info.session_id == self._session.session_id:
            self._end_picker()
            self._append_log(Text("已在当前会话中。", style="dim"))
            return
        self.state = SessionState.RESUMING
        self.query_one(ResumePicker).display = False
        self.query_one("#composer").display = True
        self.query_one("#input", ChatInput).focus()
        self._append_log(Text("正在恢复会话 · Esc 取消", style="dim"))
        self._resume_cancel = asyncio.Event()
        self._resume_task = asyncio.create_task(
            self._restore(info, self._resume_cancel)
        )

    async def _restore(self, info: SessionInfo, cancel: asyncio.Event) -> None:
        previous = self._runtime
        assert previous is not None and self.provider is not None
        try:
            candidate = await prepare_resume(
                previous.session.work_dir,
                info,
                self.provider,
                self._tools,
                context_window=previous.context_window,
                mode=self.mode,
                instructions=previous.instructions,
                memory=previous.memory,
                cancel=cancel,
                scheduler=self._scheduler,
                secrets=self._secrets,
            )
        except asyncio.CancelledError:
            self._append_log(Text("已取消恢复。", style="dim"))
        except ResumeError as error:
            self._append_log(Text(str(error), style="dim"))
        except (OSError, ValueError, RuntimeError):
            self._append_log(Text("无法恢复会话，请检查存档和目录权限。", style="dim"))
        else:
            if cancel.is_set():
                await candidate.runtime.close_writer()
                self._append_log(Text("已取消恢复。", style="dim"))
                return
            self._resume_cancel = None
            await self._end_hooks(previous)
            self._runtime = candidate.runtime
            candidate.runtime.tasks.enabled = self._subagent_background
            self._session = candidate.runtime.session
            self.conv = candidate.conversation
            self._scheduler.activate(candidate.runtime)
            self._usage = candidate.usage
            self._usage_incomplete = candidate.usage_incomplete
            self._refresh_status()
            self._replay_history()
            await self._worktrees.restore(candidate.runtime)
            for notice in candidate.notices:
                self._append_log(Text(notice, style="dim"))
            try:
                await previous.close_writer()
            except (OSError, ValueError, RuntimeError):
                self._append_log(
                    Text("关闭原会话存档时出错，当前会话已恢复。", style="dim")
                )
            await self._session_hook(HookEvent.SESSION_RESUME, candidate.runtime)
        finally:
            self._resume_task = None
            self._resume_cancel = None
            self._end_picker()

    async def _new_session(self) -> None:
        previous = self._runtime
        if previous is None:
            self._command_ui.output("当前会话没有可用的存档目录。")
            return
        try:
            session = SessionContext.create(previous.session.work_dir)
            writer = SessionWriter.open(session, secrets=self._secrets)
            if writer is None:
                raise OSError("新会话已被占用")
        except (OSError, ValueError, RuntimeError):
            self._command_ui.output("无法开启新存档，当前会话继续保留。")
            return
        runtime = SessionRuntime(
            session,
            previous.context_window,
            writer=writer,
            instructions=previous.instructions,
            memory=previous.memory,
            scheduler=self._scheduler,
        )
        runtime.tasks.enabled = self._subagent_background
        await self._end_hooks(previous)
        self._runtime, self._session, self.conv = runtime, session, Conversation()
        await self._worktrees.reset(runtime)
        self._scheduler.activate(runtime)
        self._usage = Usage()
        self._usage_incomplete = False
        self._iteration = 0
        self.query_one("#log", RichLog).clear()
        self._refresh_status()
        self._command_ui.output(f"已开启新会话 {session.session_id}。")
        try:
            await previous.close_writer()
        except OSError:
            self._command_ui.output("关闭原会话存档时出错，当前已进入新会话。")
        await self._session_hook(HookEvent.SESSION_START, runtime)

    async def _session_hook(self, event: HookEvent, runtime: SessionRuntime) -> None:
        hooks = self._hooks
        if hooks is not None:
            state = runtime.hook_state
            await hooks.dispatch(
                event,
                state,
                state.waiting,
                runtime.session.session_id,
                str(self.mode),
            )

    async def _end_hooks(self, runtime: SessionRuntime) -> None:
        await self._teams.detach(runtime)
        await runtime.tasks.close()
        state = runtime.hook_state
        if self._hooks is None or state.session_ended:
            return
        state.session_ended = True
        await state.cancel_tasks()
        state.waiting.close()
        try:
            async with asyncio.timeout(5):
                await self._session_hook(HookEvent.SESSION_END, runtime)
                await asyncio.gather(*state.jobs, return_exceptions=True)
        except TimeoutError:
            self._command_ui.output("会话结束钩子收尾超时。")
        finally:
            await state.cancel_tasks()

    def _role_binding(self, names: tuple[str, ...]) -> str | None:
        assert self._catalog is not None
        roles = self._catalog.current_roles(names)
        if roles is None:
            return None
        fingerprints = [
            f"{role.name}\0{role.source}\0{role.path}\0{role.fingerprint}"
            for role in roles
        ]
        return sha256("\n".join(fingerprints).encode("utf-8")).hexdigest()

    def _start_hook_task(
        self, rule: HookRule, owner: str, source: Agent | None
    ) -> None:
        runtime, catalog = self._runtime, self._catalog
        if (
            runtime is None
            or catalog is None
            or self.provider is None
            or runtime.tasks.closed
        ):
            raise ValueError("当前会话无法启动子 Agent")
        role = catalog.find(rule.action.agent_name)
        if role is None:
            raise ValueError("未知钩子子 Agent 角色")
        if not runtime.tasks.enabled:
            raise ValueError("后台子任务已关闭")
        worker = ChildRunner(source or _agent(self), role, Mode.PLAN)
        runtime.tasks.start(
            rule.name,
            worker,
            mask_credentials(rule.action.text, self._secrets),
            owner=owner,
            background=True,
            origin="hook:project" if rule.project else "hook:user",
            readonly=True,
            cleanup=worker.close,
            finish_round=worker.workspace.finish,
        )

    def _replay_history(self) -> None:
        log = self.query_one("#log", RichLog)
        log.clear()
        messages = self.conv.messages()
        self._append_log(Text(f"已恢复会话，共 {len(messages)} 条消息。", style="dim"))
        for message in messages:
            if message.role == "user":
                self._append_log(user_block(message.content))
            elif message.role == "assistant":
                if message.content:
                    self._append_log(render_markdown(message.content, None))
                for call in message.tool_calls:
                    self._append_log(tool_line(call.name, call.input))
            else:
                for item in message.tool_results:
                    result = Result(content=item.content, is_error=item.is_error)
                    self._append_log(
                        tool_result_summary(result, log.scrollable_content_region.width)
                    )
        log.scroll_end(animate=False)

    def _start_compact(self) -> None:
        if self._runtime is None:
            self._append_log(Text("当前会话未启用上下文管理", style="dim"))
            return
        self._begin_streaming()
        self._stream_task = asyncio.create_task(_consume_compact(self))

    def _begin_streaming(self) -> None:
        self.state = SessionState.STREAMING
        self._turn_cancel = asyncio.Event()
        self.turn_start = monotonic()
        self.cur_reply = ""
        self._spinner_index = 0
        self.query_one("#streaming-area").display = True
        _refresh_streaming(self)
        self._timer = self.set_interval(0.1, lambda: _tick(self))

    def _append_log(self, block: RenderableType) -> None:
        log = self.query_one("#log", RichLog)
        log.write(block, scroll_end=log.is_vertical_scroll_end)

    def _refresh_status(self) -> None:
        if self.provider is not None:
            self.query_one("#statusbar", Static).update(
                statusbar(
                    str(self.mode)
                    if self._permission_engine is not None
                    else self.provider.name,
                    self.provider.model,
                    plan_mode=self.mode is Mode.PLAN
                    and self._permission_engine is None,
                    usage=self._usage,
                    team=self._teams.status(),
                )
            )

    def _show_approval(self, request: ApprovalRequest) -> None:
        if request.respond.done():
            return
        if self._approval is not None:
            self._queued_approvals.append(request)
            return
        self._approval = request
        request.respond.add_done_callback(
            lambda _: self.call_next(self._settle_approval, request)
        )
        self.query_one("#approval-text", Static).update(approval_text(request))
        self.query_one("#approval").display = True
        self.query_one("#approval-detail", VerticalScroll).scroll_home(animate=False)
        options = self.query_one("#approval-options", ApprovalOptions)
        options.get_option_at_index(1).disabled = not request.allow_forever
        options.highlighted = 0
        options.focus()

    def _show_task_approval(self, task: TaskRun, request: ApprovalRequest) -> None:
        self._show_approval(request)

    def _settle_approval(self, request: ApprovalRequest) -> None:
        if self._approval is request and request.respond.done():
            self._hide_approval()

    def _hide_approval(self) -> None:
        if self._approval is not None:
            self._approval = None
            self.query_one("#approval").display = False
            self.query_one("#input", ChatInput).focus()
        while self._approval is None and self._queued_approvals:
            request = self._queued_approvals.popleft()
            if not request.respond.done():
                self._show_approval(request)
        self._teams.schedule()

    def _stop_timer(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    def _finish_streaming(self) -> None:
        self._stop_timer()
        self._stream_task = None
        self.cur_reply = ""
        self._compact_activity = ""
        self._cur_tools.clear()
        self._foreground_task = None
        if self._approval is not None and (
            not self._approval.task_id or self._approval.respond.done()
        ):
            self._hide_approval()
        self._turn_cancel = None
        self._iteration = 0
        self.query_one("#streaming", Static).update("")
        self.query_one("#streaming-area").display = False
        self.state = SessionState.IDLE
        self._teams.turn_finished()

    def _prepare_exit_screen(self) -> None:
        driver = self._driver
        if not isinstance(driver, NoAltScreenDriver):
            return

        row = 0
        if self.state is not SessionState.SELECTING:
            log = self.query_one("#log", RichLog)
            area = log.scrollable_content_region
            remaining_lines = len(log.lines) - log.scroll_offset.y
            row = area.y + min(area.height, max(0, remaining_lines))
        driver.set_exit_row(row)

    async def action_quit(self) -> None:
        self._prepare_exit_screen()
        try:
            await self._close_resources()
        finally:
            self.exit()

    async def _close_resources(self) -> str | None:
        if self._closing_task is None:
            self._closing_task = asyncio.create_task(self._settle_resources())
        return await asyncio.shield(self._closing_task)

    async def _settle_resources(self) -> str | None:
        self._stop_timer()
        self._cancel_scan()
        if self._turn_cancel is not None:
            self._turn_cancel.set()
        if self._resume_cancel is not None:
            self._resume_cancel.set()
        for task in (self._stream_task, self._resume_task):
            if task is not None:
                await task
        if self._maintenance_task is not None:
            await asyncio.shield(self._maintenance_task)
        if self._scheduler.has_explicit:
            self._append_log(Text("正在保存长期记忆…", style="dim"))
        await self._scheduler.shutdown()
        notice = None
        if self._runtime is not None:
            await self._end_hooks(self._runtime)
            try:
                await self._runtime.close_writer()
            except OSError:
                notice = "关闭会话存档时出错，请在下次启动时核对最后一轮记录。"
        await self._worktrees.close()
        if self._cleanup_task is not None:
            await self._cleanup_task
        if self.provider is not None:
            provider, self.provider = self.provider, None
            await provider.aclose()
        return notice

    async def _shutdown(self) -> None:
        # Textual removes every widget before on_unmount. Settle foreground
        # approvals and consume their final events while the chat is still mounted.
        try:
            notice = await self._close_resources()
        finally:
            await super()._shutdown()
        if notice:
            self.error_console.print(notice)

    def action_cancel_turn(self) -> None:
        if self.state is SessionState.RESUMING:
            if self._resume_cancel is not None:
                self._resume_cancel.set()
            elif self._resume_task is None:
                self._cancel_scan()
                self._end_picker()
                self._append_log(Text("已取消恢复。", style="dim"))
        elif self._turn_cancel is not None:
            self._turn_cancel.set()

    def action_cancel_or_dismiss_completion(self) -> None:
        if isinstance(self.screen, (ConfirmAction, NoteEditor)):
            self.screen.action_cancel()
            return
        if self._approval is not None and self._catalog is not None:
            if not self._approval.respond.done():
                self._approval.respond.set_result(Outcome.DENY_ONCE)
            self._hide_approval()
            return
        composer = self.query_one("#input", ChatInput)
        menu = self.query_one("#completion", CompletionMenu)
        if menu.display and composer.has_focus:
            menu.dismiss(composer.text)
        elif (
            self._foreground_task is not None
            and self._runtime is not None
            and self._runtime.tasks.enabled
        ):
            self._runtime.tasks.move(self._foreground_task, "moved_to_background")
        else:
            self.action_cancel_turn()

    async def _set_mode(self, mode: Mode) -> None:
        self.mode = mode
        if mode is Mode.PLAN and self._runtime is not None and self._hooks is not None:
            await self._runtime.hook_state.cancel_tasks(execution=True)
        if mode is Mode.PLAN and self._runtime is not None:
            await self._teams.enter_plan()
            await self._runtime.tasks.cancel_where(lambda task: not task.readonly)
        self._refresh_status()

    async def action_cycle_mode(self) -> None:
        if self.state is SessionState.IDLE and not isinstance(
            self.screen, (ConfirmAction, NoteEditor)
        ):
            await self._set_mode(Mode((int(self.mode) + 1) % len(Mode)))

    async def action_interrupt_or_quit(self) -> None:
        if self.state is SessionState.MAINTENANCE:
            self._command_ui.output("正在结算回退，请等候。")
        elif self.state in (
            SessionState.SUBMITTING,
            SessionState.STREAMING,
            SessionState.RESUMING,
        ):
            self.action_cancel_turn()
        elif (
            self._approval is not None
            and self._approval.task_id
            and self._runtime is not None
        ):
            await self._runtime.tasks.cancel_where(
                lambda task: task.id == self._approval.task_id
            )
        else:
            await self.action_quit()
