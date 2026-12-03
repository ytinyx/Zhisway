from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from time import monotonic
from typing import TYPE_CHECKING

from rich.text import Text
from textual.containers import VerticalScroll
from textual.widgets import RichLog, Static

from .. import __version__
from ..agent import Agent, Phase
from ..compact.compact import CompactEvent, TriggerKind
from ..llm import ProviderError, Usage, new_provider
from ..session import Origin, Record
from ..skills.executor import ForkProfiles
from .view import (
    error_block,
    render_markdown,
    streaming_block,
    tool_line,
    tool_result_summary,
)

if TYPE_CHECKING:
    from ..skills import Skill
    from .app import ZhiswayApp

_SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def _refresh_streaming(app: ZhiswayApp) -> None:
    area = app.query_one("#streaming-area", VerticalScroll)
    follow = area.is_vertical_scroll_end
    frame = _SPINNER_FRAMES[app._spinner_index]
    elapsed_s = int(monotonic() - app.turn_start)
    activity = app._compact_activity
    task = app._foreground_task
    if not activity and task is not None:
        actions = (
            "Esc 转后台 · Ctrl+C 取消" if app._subagent_background else "Ctrl+C 取消"
        )
        activity = f"前台子 Agent {task.id} · {actions}"
    app.query_one("#streaming", Static).update(
        streaming_block(
            app.cur_reply,
            frame,
            elapsed_s,
            app._cur_tools,
            app._iteration,
            activity=activity,
        )
    )
    if follow:
        area.scroll_end(animate=False)


def _tick(app: ZhiswayApp) -> None:
    from .app import SessionState

    if app.state is SessionState.STREAMING:
        app._spinner_index = (app._spinner_index + 1) % len(_SPINNER_FRAMES)
        _refresh_streaming(app)


def _agent(app: ZhiswayApp) -> Agent:
    provider = app.provider
    assert provider is not None
    return Agent(
        provider,
        app._tools,
        __version__,
        secrets=app._secrets,
        permission_engine=app._permission_engine,
        runtime=app._runtime,
        skills=app._skills,
        hooks=app._hooks,
        fork_profiles=ForkProfiles(
            app.providers,
            app.providers[app._provider_index],
            lambda config: new_provider(config, call_log=app._call_log),
        )
        if app._skills is not None or app._catalog is not None
        else None,
        catalog=app._catalog,
        task_approval=app._show_task_approval,
        worktrees=app._worktrees.manager,
        team=app._teams.scope(),
    )


def _show_compact_stage(app: ZhiswayApp, event: CompactEvent) -> None:
    if event.error:
        app._compact_activity = ""
        app._append_log(Text(f"压缩结束 · {event.error}", style="dim"))
    elif event.after_tokens is not None:
        app._compact_activity = ""
        change = "降至" if event.after_tokens < event.before_tokens else "变为"
        prefix = "已压缩" if event.trigger is TriggerKind.MANUAL else "已压缩本轮上下文"
        app._append_log(
            Text(
                f"{prefix}，估算 Token 从 {event.before_tokens:,} {change} {event.after_tokens:,}",
                style="dim",
            )
        )
    elif event.trigger is TriggerKind.EMERGENCY:
        app.cur_reply = ""
        app._compact_activity = "上下文撞墙，自动压缩中"
    else:
        app._compact_activity = "正在压缩上下文"
    _refresh_streaming(app)


async def _consume_compact(app: ZhiswayApp) -> None:
    try:
        async with aclosing(
            _agent(app).run_force_compact(app.conv, app.mode, app._turn_cancel)
        ) as events:
            async for event in events:
                _show_compact_stage(app, event)
        if app._runtime and app._runtime.archive_notice:
            app._append_log(Text(app._runtime.archive_notice, style="dim"))
            app._runtime.archive_notice = ""
    finally:
        app._finish_streaming()


async def _consume_agent_events(
    app: ZhiswayApp,
    question: str,
    origin: Origin = "user",
    skill: Skill | None = None,
    skill_args: str | None = None,
    prepare: Callable[[], Awaitable[str]] | None = None,
    *,
    submission_notes: tuple[tuple[int, str], ...] = (),
) -> None:
    try:
        if prepare is not None:
            cancel = app._turn_cancel
            assert cancel is not None
            loading = asyncio.ensure_future(prepare())
            stopping = asyncio.create_task(cancel.wait())
            try:
                await asyncio.wait(
                    (loading, stopping), return_when=asyncio.FIRST_COMPLETED
                )
                if cancel.is_set():
                    app._append_log(Text("已取消获取 MCP 提示词。", style="dim"))
                    return
                question = loading.result()
            except ValueError as error:
                app._command_ui.output(str(error))
                return
            finally:
                for task in (loading, stopping):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(loading, stopping, return_exceptions=True)
        async with aclosing(
            _agent(app).run(
                app.conv,
                question,
                app.mode,
                app._turn_cancel,
                origin=origin,
                skill=skill,
                skill_args=skill_args,
                submission_notes=submission_notes,
            )
        ) as events:
            async for event in events:
                if event.foreground_task is not None:
                    app._foreground_task = event.foreground_task
                if event.compact is not None:
                    _show_compact_stage(app, event.compact)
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
                    if app._runtime is not None:
                        await app._runtime.archive(
                            Record(
                                "usage",
                                usage=event.usage,
                                usage_incomplete=app._usage_incomplete,
                            )
                        )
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
                        if tool.name == "agent":
                            app._foreground_task = None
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
