from enum import Enum
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.driver import Driver
from textual.widgets import OptionList, RichLog, Static, TextArea

from .. import __version__
from ..config import ProviderConfig
from ..conversation import Conversation
from ..llm import Provider
from ..prompt import render_banner
from .select import provider_at, provider_options
from .view import statusbar


class SessionState(Enum):
    SELECTING = "selecting"
    IDLE = "idle"
    STREAMING = "streaming"


class ZhiswayApp(App[None]):
    TITLE = "Zhisway"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+c", "quit", "退出", priority=True)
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
        *,
        driver_class: type[Driver] | None = None,
    ) -> None:
        super().__init__(driver_class=driver_class)
        self.providers = providers
        self.state = SessionState.SELECTING if len(providers) > 1 else SessionState.IDLE
        self.provider: Provider | None = None
        self.conv = Conversation()

    def compose(self) -> ComposeResult:
        if self.state is SessionState.SELECTING:
            yield provider_options(self.providers)
        with Vertical(id="chat"):
            yield RichLog(id="log", min_width=1, wrap=True, auto_scroll=False)
            with VerticalScroll(id="streaming-area"):
                yield Static(id="streaming", markup=False)
            with Horizontal(id="composer"):
                yield Static("❯", id="input-prompt", markup=False)
                yield TextArea(id="input", placeholder="输入问题")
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
        if self.state is SessionState.SELECTING:
            await self._select_provider(event.option_index)

    async def _select_provider(self, index: int) -> None:
        self.provider = provider_at(self.providers, index)
        if self.state is SessionState.SELECTING:
            await self.query_one("#providers", OptionList).remove()
        self.state = SessionState.IDLE
        self.query_one("#chat").display = True
        self.query_one("#statusbar", Static).update(
            statusbar(self.provider.name, self.provider.model)
        )
        self.query_one("#input", TextArea).focus()

    async def action_quit(self) -> None:
        try:
            if self.provider is not None:
                await self.provider.aclose()
        finally:
            self.exit()
