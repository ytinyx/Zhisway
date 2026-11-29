from __future__ import annotations

import asyncio
from contextlib import aclosing
from time import monotonic
from typing import TYPE_CHECKING

from textual.containers import VerticalScroll
from textual.widgets import RichLog, Static

from ..agent import Agent, Phase
from ..llm import ProviderError
from .view import (
    error_block,
    render_markdown,
    streaming_block,
    tool_line,
    tool_result_summary,
)

if TYPE_CHECKING:
    from .app import ZhiswayApp

_SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def _refresh_streaming(app: ZhiswayApp) -> None:
    area = app.query_one("#streaming-area", VerticalScroll)
    follow = area.is_vertical_scroll_end
    frame = _SPINNER_FRAMES[app._spinner_index]
    elapsed_s = int(monotonic() - app.turn_start)
    app.query_one("#streaming", Static).update(
        streaming_block(app.cur_reply, frame, elapsed_s, app._cur_tool)
    )
    if follow:
        area.scroll_end(animate=False)


def _tick(app: ZhiswayApp) -> None:
    from .app import SessionState

    if app.state is SessionState.STREAMING:
        app._spinner_index = (app._spinner_index + 1) % len(_SPINNER_FRAMES)
        _refresh_streaming(app)


async def _consume_agent_events(app: ZhiswayApp, question: str) -> None:
    provider = app.provider
    assert provider is not None
    agent = Agent(provider, app._tools, secrets=app._secrets)

    try:
        async with aclosing(agent.run(app.conv, question)) as events:
            async for event in events:
                if event.err is not None:
                    app._append_log(error_block(event.err))
                    break
                if event.text:
                    app.cur_reply += event.text
                    _refresh_streaming(app)
                if (tool := event.tool) is not None:
                    if tool.phase is Phase.START:
                        if app.cur_reply:
                            app._append_log(render_markdown(app.cur_reply, None))
                            app.cur_reply = ""
                        app._cur_tool = (tool.name, tool.args_preview)
                    else:
                        app._append_log(tool_line(tool.name, tool.args_preview))
                        if tool.result is not None:
                            log = app.query_one("#log", RichLog)
                            width = log.scrollable_content_region.width
                            app._append_log(tool_result_summary(tool.result, width))
                        app._cur_tool = None
                    _refresh_streaming(app)
                if event.done:
                    elapsed_s = monotonic() - app.turn_start
                    app._append_log(render_markdown(app.cur_reply, elapsed_s))
                    break
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        app._append_log(error_block(ProviderError("request")))
    finally:
        app._finish_streaming()
