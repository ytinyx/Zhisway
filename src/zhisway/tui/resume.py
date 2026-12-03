"""Browse archived sessions in the terminal."""

from time import time
from typing import ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import Input, OptionList, Static

from ..application.resume import ResumeCandidate as ResumeCandidate
from ..application.resume import ResumeError as ResumeError
from ..application.resume import prepare_resume as prepare_resume
from ..session import SessionInfo


def _relative_time(modified_at: float) -> str:
    seconds = max(0, int(time() - modified_at))
    for unit, length in (("天", 86400), ("小时", 3600), ("分钟", 60)):
        if seconds >= length:
            return f"{seconds // length} {unit}前"
    return "刚刚"


class ResumeFilter(Input):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("up", "move_cursor(-1)", show=False, priority=True),
        Binding("down", "move_cursor(1)", show=False, priority=True),
    ]

    def action_move_cursor(self, delta: int) -> None:
        options = self.screen.query_one("#resume-options", OptionList)
        if options.option_count:
            options.highlighted = max(
                0, min(options.option_count - 1, (options.highlighted or 0) + delta)
            )


class ResumePicker(Vertical):
    class Selected(Message):
        def __init__(self, info: SessionInfo) -> None:
            super().__init__()
            self.info = info

    DEFAULT_CSS = """
    ResumePicker { display: none; height: 1fr; }
    #resume-options { height: 1fr; }
    """

    def compose(self) -> ComposeResult:
        yield Static(
            "恢复会话 · ↑↓ 选择 · Enter 确认 · Esc 返回", id="resume-hint", markup=False
        )
        yield ResumeFilter(placeholder="输入标题关键词", id="resume-filter")
        yield OptionList(id="resume-options", markup=False)

    def show_items(self, items: list[SessionInfo]) -> None:
        self.items = items
        self.display = True
        search = self.query_one(ResumeFilter)
        search.value = ""
        self.filter_items("")
        search.focus()

    def filter_items(self, query: str) -> None:
        self.visible_items = [
            i for i in self.items if query.casefold() in i.title.casefold()
        ]
        options = self.query_one(OptionList)
        options.clear_options()
        options.add_options(
            [
                Text(
                    f"{i.title} · {_relative_time(i.modified_at)} · {i.model or '未知模型'} · {i.size_bytes:,} B"
                )
                for i in self.visible_items
            ]
        )
        if self.visible_items:
            options.highlighted = 0

    def on_input_changed(self, event: Input.Changed) -> None:
        if self.display:
            self.filter_items(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if self.display:
            index = self.query_one(OptionList).highlighted
            if index is not None:
                self.post_message(self.Selected(self.visible_items[index]))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.post_message(self.Selected(self.visible_items[event.option_index]))
