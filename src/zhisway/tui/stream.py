from __future__ import annotations

import asyncio
from contextlib import aclosing
from time import monotonic
from typing import TYPE_CHECKING

from rich.text import Text
from textual.containers import VerticalScroll
from textual.widgets import RichLog, Static

from .. import __version__
from ..agent import Agent, Phase
from ..llm import ProviderError, Usage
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
        streaming_block(app.cur_reply, frame, elapsed_s, app._cur_tools, app._iteration)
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
    agent = Agent(
        provider,
        app._tools,
        __version__,
        secrets=app._secrets,
        permission_engine=app._permission_engine,
        runtime=app._runtime,
    )

    try:
        async with aclosing(
            agent.run(app.conv, question, app.mode, app._turn_cancel)
        ) as events:
            async for event in events:
                if event.approval is not None:
                    app._show_approval(event.approval)
                if event.err is not None:
                    app._append_log(error_block(event.err))
                    break
                if event.text:
                    app.cur_reply += event.text
                    _refresh_streaming(app)
                if event.iter:
                    app._iteration = event.iter
                    _refresh_streaming(app)
                if event.usage is not None:
                    app._usage = Usage(
                        app._usage.input_tokens + event.usage.input_tokens,
                        app._usage.output_tokens + event.usage.output_tokens,
                    )
                    app._refresh_status()
                if event.notice:
                    app._append_log(Text(event.notice, style="dim"))
                if (tool := event.tool) is not None:
                    if tool.phase is Phase.START:
                        if app.cur_reply:
                            app._append_log(render_markdown(app.cur_reply, None))
                            app.cur_reply = ""
                        app._cur_tools.append((tool.name, tool.args_preview))
                    else:
                        app._append_log(tool_line(tool.name, tool.args_preview))
                        if tool.result is not None:
                            log = app.query_one("#log", RichLog)
                            width = log.scrollable_content_region.width
                            app._append_log(tool_result_summary(tool.result, width))
                        if app._cur_tools:
                            app._cur_tools.pop(0)
                    _refresh_streaming(app)
                if event.done:
                    elapsed_s = monotonic() - app.turn_start
                    if not event.notice:
                        app._append_log(render_markdown(app.cur_reply, elapsed_s))
                    break
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        app._append_log(error_block(ProviderError("request")))
    finally:
        app._finish_streaming()
