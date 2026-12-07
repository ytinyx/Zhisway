from typing import ClassVar

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static, TextArea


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
    ConfirmAction VerticalScroll { height: auto; max-height: 60vh; }
    """
    BINDINGS: ClassVar = [Binding("escape", "cancel", priority=True, show=False)]

    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text

    def compose(self) -> ComposeResult:
        with Vertical():
            with VerticalScroll():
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


class NoteEditor(ModalScreen[str | None]):
    DEFAULT_CSS = """
    NoteEditor { align: center middle; }
    NoteEditor > Vertical {
        width: 90%;
        height: 80%;
        border: round $primary;
        padding: 1;
        background: $surface;
    }
    NoteEditor Horizontal { height: auto; align: right middle; }
    NoteEditor TextArea { height: 1fr; }
    """
    BINDINGS: ClassVar = [Binding("escape", "cancel", priority=True, show=False)]

    def __init__(self, title: str, body: str) -> None:
        super().__init__()
        self.title = title
        self.body = body

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.title, markup=False)
            yield TextArea(self.body)
            with Horizontal():
                yield Button("取消", id="note-cancel")
                yield Button("保存", id="note-save", variant="primary")

    def on_mount(self) -> None:
        self.query_one(TextArea).focus()

    @on(Button.Pressed)
    def choose(self, event: Button.Pressed) -> None:
        if event.button.id == "note-save":
            self.dismiss(self.query_one(TextArea).text)
        else:
            self.action_cancel()

    def action_cancel(self) -> None:
        self.dismiss(None)
