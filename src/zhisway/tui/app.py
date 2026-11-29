import asyncio
from contextlib import suppress
from enum import Enum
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
from ..agent import ApprovalRequest, Mode
from ..agent.runtime import SessionRuntime
from ..compact.state import SessionContext
from ..config import ProviderConfig, effective_context_window
from ..conversation import Conversation
from ..llm import Provider, Usage
from ..llm.call_log import ModelCallLog
from ..permission import Outcome
from ..permission.engine import Engine
from ..prompt import render_banner
from ..tool import Registry
from .commands import dispatch_command
from .select import provider_at, provider_options
from .stream import _consume_agent_events, _consume_compact, _refresh_streaming, _tick
from .view import NoAltScreenDriver, approval_text, statusbar, user_block


class SessionState(Enum):
    SELECTING = "selecting"
    IDLE = "idle"
    STREAMING = "streaming"


class ChatInput(TextArea):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter", "submit", "提交", priority=True),
        Binding("shift+enter,ctrl+j", "newline", "换行", priority=True),
    ]

    class Submitted(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    def action_submit(self) -> None:
        self.post_message(self.Submitted(self.text))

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
        Binding("escape", "cancel_turn", "取消本轮", priority=True),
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
    ) -> None:
        super().__init__(driver_class=driver_class)
        self.providers = providers
        self._tools = registry if registry is not None else Registry()
        self._secrets = tuple(provider.api_key for provider in providers)
        self._call_log = call_log
        self.state = SessionState.SELECTING if len(providers) > 1 else SessionState.IDLE
        self.provider: Provider | None = None
        self.conv = Conversation()
        self.turn_start = 0.0
        self.cur_reply = ""
        self._compact_activity = ""
        self._permission_engine = permission_engine
        self._session = session
        self._runtime: SessionRuntime | None = None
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
        self._spinner_index = 0
        self._stream_task: asyncio.Task[None] | None = None
        self._timer: Timer | None = None

    def compose(self) -> ComposeResult:
        if self.state is SessionState.SELECTING:
            yield provider_options(self.providers)
        with Vertical(id="chat"):
            yield RichLog(id="log", min_width=1, wrap=True, auto_scroll=False)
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
                yield ChatInput(id="input", placeholder="输入问题 · Shift+Enter 换行")
            yield Static(id="statusbar", markup=False)

    async def on_mount(self) -> None:
        banner = render_banner(__version__, str(Path.cwd()))
        self.query_one("#log", RichLog).write(Text(banner))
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
                self._approval.respond.set_result(choices[event.option_index])
                self._hide_approval()
            return
        if self.state is SessionState.SELECTING:
            await self._select_provider(event.option_index)

    async def _select_provider(self, index: int) -> None:
        self.provider = provider_at(self.providers, index, call_log=self._call_log)
        if self._session is not None:
            self._runtime = SessionRuntime(
                self._session, effective_context_window(self.providers[index])
            )
        if self.state is SessionState.SELECTING:
            await self.query_one("#providers", OptionList).remove()
        self.state = SessionState.IDLE
        self.query_one("#chat").display = True
        self._refresh_status()
        self.query_one("#input", TextArea).focus()

    async def on_chat_input_submitted(self, event: ChatInput.Submitted) -> None:
        await self.submit(event.text)

    async def submit(self, text: str) -> None:
        if self.state is not SessionState.IDLE or not text.strip():
            return
        self.query_one("#input", ChatInput).clear()
        if text.strip().startswith("/"):
            await dispatch_command(self, text.strip())
        else:
            self._start_turn(text)

    def _start_turn(self, text: str) -> None:
        self._begin_streaming()
        self._append_log(user_block(text))
        self._stream_task = asyncio.create_task(_consume_agent_events(self, text))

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
                )
            )

    def _show_approval(self, request: ApprovalRequest) -> None:
        self._approval = request
        self.query_one("#approval-text", Static).update(approval_text(request))
        self.query_one("#approval").display = True
        self.query_one("#approval-detail", VerticalScroll).scroll_home(animate=False)
        options = self.query_one("#approval-options", ApprovalOptions)
        options.highlighted = 0
        options.focus()

    def _hide_approval(self) -> None:
        if self._approval is not None:
            self._approval = None
            self.query_one("#approval").display = False
            self.query_one("#input", ChatInput).focus()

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
        self._hide_approval()
        self._turn_cancel = None
        self._iteration = 0
        self.query_one("#streaming", Static).update("")
        self.query_one("#streaming-area").display = False
        self.state = SessionState.IDLE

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
        # Capture the visible history before cancelling the stream changes the layout.
        self._prepare_exit_screen()
        self._stop_timer()
        try:
            task = self._stream_task
            if task is not None and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            if self.provider is not None:
                provider, self.provider = self.provider, None
                await provider.aclose()
        finally:
            self.exit()

    def action_cancel_turn(self) -> None:
        if self._turn_cancel is not None:
            self._turn_cancel.set()

    def action_cycle_mode(self) -> None:
        if self.state is SessionState.IDLE:
            self.mode = Mode((int(self.mode) + 1) % len(Mode))
            self._refresh_status()

    async def action_interrupt_or_quit(self) -> None:
        if self.state is SessionState.STREAMING:
            self.action_cancel_turn()
        else:
            await self.action_quit()
