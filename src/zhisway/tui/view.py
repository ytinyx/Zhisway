import os
import sys
from itertools import islice

from rich.console import Console, Group
from rich.markdown import Markdown
from rich.padding import Padding
from rich.table import Table
from rich.text import Text

from ..agent import ApprovalRequest
from ..llm import ProviderError, Usage
from ..tool import Result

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


def render_markdown(reply: str, elapsed_s: float | None) -> Group:
    blocks = [Text("●"), Markdown(reply)]
    if elapsed_s is not None:
        blocks.append(Text(f"用时 {elapsed_s:.1f}s", style="dim"))
    return Group(*blocks)


def tool_line(name: str, args_preview: str) -> Text:
    return Text.assemble(("● ", "bold cyan"), (f"{name}({args_preview})", "bold"))


def approval_text(request: ApprovalRequest) -> Text:
    source = f"  ·  来自子 Agent {request.task_id}" if request.task_id else ""
    return Text(f"待批准  {request.name}{source}\n{request.reason}\n{request.details}")


def tool_result_summary(result: Result, width: int) -> Padding:
    status = ""
    if result.is_error:
        status = "执行失败\n"
    elif result.exit_code:
        status = f"退出码 {result.exit_code}\n"
    style = "red" if result.is_error or result.exit_code else "dim"
    available_width = max(1, width - 2)
    console = Console(width=available_width)
    lines = (
        segment
        for line in ("⎿ " + status + result.content).splitlines()
        for segment in Text(line, style=style).wrap(
            console, available_width, overflow="fold"
        )
    )
    shown = list(islice(lines, 9))
    if len(shown) > 8:
        shown[7:] = [Text("[truncated]", style=style)]
    return Padding(Group(*shown), (0, 0, 0, 2))


def error_block(error: Exception) -> Text:
    hint = (
        str(error) if isinstance(error, ProviderError) else "模型请求失败，请稍后再试。"
    )
    return Text(f"● {hint}", style="bold red")


def _token_count(value: int) -> str:
    return str(value) if value < 1000 else f"{value / 1000:.1f}k"


def statusbar(
    name: str,
    model: str,
    *,
    plan_mode: bool = False,
    usage: Usage | None = None,
    team: str = "",
) -> Table:
    table = Table.grid(expand=True)
    table.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    table.add_column(ratio=1, justify="right", no_wrap=True, overflow="ellipsis")
    provider = f"{name} [PLAN]" if plan_mode else name
    if team:
        provider = f"{provider} · {team}"
    if usage is not None:
        model = f"{model} ↑{_token_count(usage.input_tokens)} ↓{_token_count(usage.output_tokens)} tok"
    table.add_row(Text(provider), Text(model))
    return table


def streaming_block(
    reply: str,
    frame: str,
    elapsed_s: int,
    tools: list[tuple[str, str]] | None = None,
    iteration: int = 0,
    *,
    activity: str = "",
) -> Group:
    round_text = f" · 第 {iteration} 轮" if iteration else ""
    state = activity or ("执行中" if tools else "Imagining…")
    timer = Text(f"{frame} {state} ({elapsed_s}s{round_text})", style="dim")
    if activity:
        return Group(timer)
    if tools:
        return Group(*(tool_line(*tool) for tool in tools), timer)
    if reply:
        return Group(Text(f"● {reply}"), timer)
    return Group(timer)
