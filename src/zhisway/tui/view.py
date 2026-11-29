import os
import sys

from rich.console import Group
from rich.markdown import Markdown
from rich.table import Table
from rich.text import Text

from ..llm import ProviderError

if sys.platform == "win32":
    from textual.drivers.windows_driver import WindowsDriver as TerminalDriver
else:
    from textual.drivers.linux_driver import LinuxDriver as TerminalDriver


class NoAltScreenDriver(TerminalDriver):
    """Keep Textual on the terminal's main screen."""

    _exit_row: int | None = None

    def set_exit_row(self, row: int) -> None:
        """Place the shell prompt at a zero-based screen row on exit."""
        self._exit_row = row

    def start_application_mode(self) -> None:
        try:
            rows = os.get_terminal_size().lines
        except OSError:
            rows = 24
        sys.stdout.write("\n" * rows)
        sys.stdout.flush()
        super().start_application_mode()

    def write(self, data: str) -> None:
        data = data.replace("\x1b[?1049h", "").replace("\x1b[?1049l", "")
        if data:
            super().write(data)

    def stop_application_mode(self) -> None:
        super().stop_application_mode()
        if self._exit_row is not None:
            self.write(f"\x1b[0m\x1b[{self._exit_row + 1};1H\x1b[J")
            self.flush()


def user_block(text: str) -> Text:
    return Text(f"● {text}", style="bold")


def render_markdown(reply: str, elapsed_s: float) -> Group:
    return Group(
        Text("●"), Markdown(reply), Text(f"用时 {elapsed_s:.1f}s", style="dim")
    )


def error_block(error: Exception) -> Text:
    hint = (
        str(error) if isinstance(error, ProviderError) else "模型请求失败，请稍后再试。"
    )
    return Text(f"● {hint}", style="bold red")


def statusbar(name: str, model: str) -> Table:
    table = Table.grid(expand=True)
    table.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    table.add_column(ratio=1, justify="right", no_wrap=True, overflow="ellipsis")
    table.add_row(Text(name), Text(model))
    return table


def streaming_block(reply: str, frame: str, elapsed_s: int) -> Group:
    timer = Text(f"{frame} Imagining… ({elapsed_s}s)", style="dim")
    if reply:
        return Group(Text(f"● {reply}"), timer)
    return Group(timer)
