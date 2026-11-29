from __future__ import annotations

import asyncio
from contextlib import aclosing
from time import monotonic
from typing import TYPE_CHECKING

from textual.containers import VerticalScroll
from textual.widgets import Static

from ..llm import Message, ProviderError
from .view import error_block, render_markdown, streaming_block

if TYPE_CHECKING:
    from .app import ZhiswayApp

_SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def _refresh_streaming(app: ZhiswayApp) -> None:
    area = app.query_one("#streaming-area", VerticalScroll)
    follow = area.is_vertical_scroll_end
    frame = _SPINNER_FRAMES[app._spinner_index]
    elapsed_s = int(monotonic() - app.turn_start)
    app.query_one("#streaming", Static).update(
        streaming_block(app.cur_reply, frame, elapsed_s)
    )
    if follow:
        area.scroll_end(animate=False)


def _tick(app: ZhiswayApp) -> None:
    from .app import SessionState

    if app.state is SessionState.STREAMING:
        app._spinner_index = (app._spinner_index + 1) % len(_SPINNER_FRAMES)
        _refresh_streaming(app)


async def _consume_stream(app: ZhiswayApp, question: str) -> None:
    provider = app.provider
    assert provider is not None
    messages = app.conv.messages()
    messages.append(Message(role="user", content=question))
    terminal_event = None

    try:
        async with aclosing(provider.stream(messages)) as events:
            async for event in events:
                if event.err is not None or event.done:
                    terminal_event = event
                    break
                if event.text:
                    app.cur_reply += event.text
                    _refresh_streaming(app)

        if terminal_event and terminal_event.done and terminal_event.err is None:
            elapsed_s = monotonic() - app.turn_start
            app._append_log(render_markdown(app.cur_reply, elapsed_s))
            app.conv.add_user(question)
            app.conv.add_assistant(app.cur_reply)
        else:
            error = terminal_event.err if terminal_event else None
            app._append_log(error_block(error or ProviderError("request")))
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        app._append_log(error_block(ProviderError("request")))
    finally:
        app._finish_streaming()
