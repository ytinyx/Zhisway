from typing import ClassVar

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static


class ConfirmAction(ModalScreen[bool]):
    DEFAULT_CSS = """
    ConfirmAction { align: center middle; }
    ConfirmAction > Vertical {
        width: 70%;
        height: auto;
        border: round $warning;
        padding: 1;
        background: $surface;
    }
    ConfirmAction Horizontal { height: auto; align: right middle; }
    """
    BINDINGS: ClassVar = [Binding("escape", "cancel", priority=True, show=False)]

    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.text, markup=False)
            with Horizontal():
                yield Button("取消", id="confirm-cancel")
                yield Button("确认", id="confirm-apply", variant="warning")

    def on_mount(self) -> None:
        self.query_one("#confirm-cancel").focus()

    @on(Button.Pressed)
    def choose(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm-apply")

    def action_cancel(self) -> None:
        self.dismiss(False)
