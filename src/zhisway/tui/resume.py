"""Choose an archive and prepare a locked replay before replacing the foreground."""

import asyncio
from contextlib import aclosing
from dataclasses import dataclass
from pathlib import Path
from time import time
from typing import ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import Input, OptionList, Static

from .. import __version__
from ..agent import Agent, Mode
from ..agent.runtime import ExtractionScheduler, SessionRuntime
from ..compact.const import automatic_threshold
from ..compact.layer1 import offload_and_snip
from ..compact.token import estimate_tokens
from ..conversation import Conversation
from ..llm import Provider, Usage
from ..memory import MemoryManager
from ..session import Record, SessionContext, SessionInfo, SessionWriter, load_session
from ..tool import Registry
from ..tool.file_history import FileHistory, HistoryError


class ResumeError(Exception):
    """An actionable diagnostic safe to display in the terminal."""


@dataclass
class ResumeCandidate:
    conversation: Conversation
    runtime: SessionRuntime
    notices: list[str]
    usage: Usage
    usage_incomplete: bool


def _check_cancel(cancel: asyncio.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise asyncio.CancelledError


async def prepare_resume(
    work_dir: Path,
    info: SessionInfo,
    provider: Provider,
    registry: Registry,
    *,
    context_window: int,
    mode: Mode,
    instructions: str,
    memory: MemoryManager | None,
    cancel: asyncio.Event | None = None,
    scheduler: ExtractionScheduler | None = None,
    secrets: tuple[str, ...] = (),
) -> ResumeCandidate:
    _check_cancel(cancel)
    session = SessionContext.open(work_dir, info.session_id)
    # Non-blocking lock acquisition. Keep ownership in this task across cancellation.
    writer = SessionWriter.open(session, existing_only=True, secrets=secrets)
    if writer is None:
        raise ResumeError("该会话正被其他终端占用。")
    try:
        history = FileHistory(session)
        if history.pending.exists():
            try:
                await asyncio.to_thread(history.settle)
            except HistoryError as error:
                raise ResumeError(str(error)) from error
        loaded = await asyncio.to_thread(load_session, session)
        _check_cancel(cancel)
        if loaded.title is None:
            raise ResumeError("存档已没有可恢复的用户消息。")
        reminder = ""
        if (
            loaded.last_activity is not None
            and int(time()) - loaded.last_activity > 6 * 3600
        ):
            reminder = "距离上次对话已超过 6 小时，请在继续前核实可能变化的情况。"
        runtime = SessionRuntime(
            session,
            context_window,
            instructions=instructions,
            memory=memory,
            scheduler=scheduler if scheduler is not None else ExtractionScheduler(),
            restore_reminder=reminder,
        )
        runtime.restore_state(loaded)
        messages = await asyncio.to_thread(
            offload_and_snip, loaded.messages, runtime.replacement, session
        )
        conv = Conversation.from_messages(messages)
        agent = Agent(provider, registry, __version__, secrets=secrets, runtime=runtime)
        overhead = await agent.request_overhead(mode, cancel)
        before = estimate_tokens(0, messages, 0, extra_bytes=overhead)
        threshold = automatic_threshold(context_window)
        compacted = False
        notices = []
        if before >= (threshold if threshold > 0 else context_window):
            async with aclosing(agent.run_force_compact(conv, mode, cancel)) as events:
                async for event in events:
                    if event.error:
                        notices.append(f"恢复时压缩失败：{event.error}")
                    if event.after_tokens is not None and not event.error:
                        compacted = True
            _check_cancel(cancel)
            if (
                estimate_tokens(0, conv.messages(), 0, extra_bytes=overhead)
                >= context_window
            ):
                raise ResumeError("历史仍超出当前模型的上下文窗口，无法恢复。")
            if compacted:
                notices.append("已按当前模型的窗口压缩历史。")
        _check_cancel(cancel)
        if compacted or loaded.discard_range:
            await writer.append_async(
                Record(
                    "compact" if compacted else "resume_boundary",
                    messages=tuple(conv.messages()),
                    discard_range=loaded.discard_range,
                )
            )
            if loaded.discard_range:
                notices.append("已修复存档末尾不完整的工具调用。")
        _check_cancel(cancel)
        if reminder:
            notices.append(reminder)
        runtime.writer = writer
        return ResumeCandidate(
            conv, runtime, notices, loaded.usage, loaded.usage_incomplete
        )
    except BaseException:
        await writer.aclose()
        _check_cancel(cancel)
        raise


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
