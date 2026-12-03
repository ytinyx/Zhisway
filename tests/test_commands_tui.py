import asyncio
import json

from textual.widgets import RichLog, Static

from zhisway.compact.state import SessionContext
from zhisway.config import ProviderConfig
from zhisway.llm import StreamEvent
from zhisway.session.writer import archive_path
from zhisway.tui import select
from zhisway.tui.app import ChatInput, ZhiswayApp


class RecordingProvider:
    name = "Fixture"
    model = "example-chat"

    def __init__(self):
        self.requests = []

    async def stream(self, request):
        self.requests.append(request)
        yield StreamEvent(text="已审查")
        yield StreamEvent(done=True)

    async def aclose(self):
        pass


def make_app(tmp_path, monkeypatch, **kwargs):
    provider = RecordingProvider()
    monkeypatch.setattr(select, "new_provider", lambda _: provider)
    config = ProviderConfig("Fixture", "openai", "placeholder", provider.model)
    session = SessionContext.create(tmp_path)
    return ZhiswayApp([config], session=session, **kwargs), provider, session


def displayed(app):
    return "\n".join(line.text for line in app.query_one("#log", RichLog).lines)


def test_keyboard_completion_fills_then_submits(tmp_path, monkeypatch):
    app, provider, _ = make_app(tmp_path, monkeypatch)

    async def scenario():
        async with app.run_test(size=(60, 26)) as pilot:
            composer = app.query_one("#input", ChatInput)
            await pilot.press("slash", "s", "t")
            assert app.query_one("#completion", Static).display
            await pilot.press("tab")
            assert composer.text == "/status"
            assert not app.query_one("#completion", Static).display
            assert "Token" not in displayed(app)
            await pilot.press("enter")
            assert "Token" in displayed(app)
            assert composer.text == ""
            assert not provider.requests

    asyncio.run(scenario())


def test_help_and_unknown_are_local(tmp_path, monkeypatch):
    app, provider, _ = make_app(tmp_path, monkeypatch)

    async def scenario():
        async with app.run_test(size=(65, 26)):
            await app.submit("/HELP review")
            await app.submit("/unknown")
            output = displayed(app)
            assert "/review" in output and "/help" in output
            assert "重点检查文件版本冲突" in output
            assert "未知命令" in output
            assert not provider.requests
            assert not app.conv.messages()

    asyncio.run(scenario())


def test_review_records_command_origin(tmp_path, monkeypatch):
    app, provider, session = make_app(tmp_path, monkeypatch)

    async def scenario():
        async with app.run_test(size=(65, 26)):
            await app.submit("/review 回退  顺序")
            task = app._stream_task
            assert task is not None
            await asyncio.wait_for(task, 3)
            assert len(provider.requests) == 1
            request = provider.requests[0].messages[-1]
            assert request.role == "user" and "回退  顺序" in request.content
            rows = [
                json.loads(line)
                for line in archive_path(session)
                .read_text(encoding="utf8")
                .splitlines()
            ]
            stored = next(row for row in rows if row.get("role") == "user")
            assert stored["origin"] == "command"
            assert "审查" in stored["content"]

    asyncio.run(scenario())
