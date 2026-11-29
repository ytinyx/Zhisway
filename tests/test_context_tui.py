import asyncio

import pytest
from textual.widgets import RichLog

from zhisway.compact.state import SessionContext
from zhisway.config import ProviderConfig
from zhisway.llm import PromptTooLongError, StreamEvent
from zhisway.permission import Mode
from zhisway.tool import new_default_registry
from zhisway.tui import select
from zhisway.tui.app import SessionState, ZhiswayApp

_SUMMARY = "<analysis>草稿</analysis><summary>用户用代号青禾。正在继续任务。</summary>"


class FixtureProvider:
    name = "Fixture"
    model = "mock"

    def __init__(self, *, emergency=False):
        self.requests = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = False
        self.emergency = emergency

    async def stream(self, request):
        self.requests.append(request)
        if request.tools:
            if self.emergency and len(self.requests) == 1:
                yield StreamEvent(err=PromptTooLongError())
                return
            yield StreamEvent(text="了解，青禾。")
        else:
            self.entered.set()
            await self.release.wait()
            yield StreamEvent(text=_SUMMARY)
        yield StreamEvent(done=True)

    async def aclose(self):
        self.closed = True


def make_app(tmp_path, monkeypatch, provider):
    monkeypatch.setattr(select, "new_provider", lambda _config: provider)
    config = ProviderConfig(
        "Fixture", "openai", "placeholder", "mock", context_window=100_000
    )
    app = ZhiswayApp(
        [config],
        new_default_registry(tmp_path),
        session=SessionContext.create(tmp_path),
    )
    for i in range(9):
        app.conv.add_user(f"旧任务 {i}，代号青禾")
        app.conv.add_assistant("x" * 8000)
    return app


def displayed(app):
    return " ".join(strip.text for strip in app.query_one("#log", RichLog).lines)


def test_manual_compact_and_unknown_commands_at_44_columns(tmp_path, monkeypatch):
    provider = FixtureProvider()
    app = make_app(tmp_path, monkeypatch, provider)

    async def check():
        async with app.run_test(size=(44, 24)) as pilot:
            await app.submit("/unknown")
            assert "未知命令" in displayed(app) and not provider.requests
            await app.submit("/plan")
            assert app.mode is Mode.PLAN and not provider.requests
            await app.submit("/compact")
            task = app._stream_task
            await asyncio.wait_for(provider.entered.wait(), 2)
            assert app.state is SessionState.STREAMING
            assert app._compact_activity == "正在压缩上下文"
            await app.submit("压缩时的输入")
            assert len(provider.requests) == 1
            provider.release.set()
            await asyncio.wait_for(task, 3)
            assert app.state is SessionState.IDLE
            assert "已压缩" in displayed(app)
            assert not provider.requests[0].tools
            assert "/compact" not in str(app.conv.messages())
            assert '"name": "read_file"' in app.conv.messages()[0].content
            assert '"name": "write_file"' not in app.conv.messages()[0].content
            await app.submit("/exit")
            await pilot.pause()
            assert provider.closed

    asyncio.run(check())


@pytest.mark.parametrize("emergency", [False, True])
def test_tui_shows_auto_and_emergency_compaction_while_pending(
    tmp_path, monkeypatch, emergency
):
    provider = FixtureProvider(emergency=emergency)
    app = make_app(tmp_path, monkeypatch, provider)

    async def check():
        async with app.run_test(size=(44, 24)):
            if not emergency:
                app._runtime.anchor = 67_000
                app._runtime.anchor_len = app.conv.length()
            await app.submit("还有什么要做？")
            task = app._stream_task
            await asyncio.wait_for(provider.entered.wait(), 2)
            expected = "上下文撞墙，自动压缩中" if emergency else "正在压缩上下文"
            assert app._compact_activity == expected
            provider.release.set()
            await asyncio.wait_for(task, 3)
            assert app.state is SessionState.IDLE and not app._compact_activity
            assert "已压缩" in displayed(app)
            assert len(provider.requests) == (3 if emergency else 2)
            assert app.conv.messages()[-1].content == "了解，青禾。"

    asyncio.run(check())


def test_cancelling_manual_compaction_keeps_previous_history(tmp_path, monkeypatch):
    provider = FixtureProvider()
    app = make_app(tmp_path, monkeypatch, provider)
    previous = app.conv.messages()

    async def check():
        async with app.run_test(size=(44, 24)) as pilot:
            await app.submit("/compact")
            task = app._stream_task
            await asyncio.wait_for(provider.entered.wait(), 2)
            await pilot.press("escape")
            await asyncio.wait_for(task, 3)
            assert app.conv.messages() == previous
            assert "已取消压缩" in displayed(app)
            assert app.state is SessionState.IDLE

    asyncio.run(check())
