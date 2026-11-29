import asyncio
from collections.abc import AsyncGenerator

import pytest

from zhisway.config import ProviderConfig
from zhisway.llm import Message, StreamEvent
from zhisway.tui import select
from zhisway.tui.app import ChatInput, ZhiswayApp


@pytest.mark.parametrize("newline_key", ["shift+enter", "ctrl+j"])
def test_multiline_draft_is_sent_only_by_enter(monkeypatch, newline_key) -> None:
    requests: list[list[Message]] = []

    class RecordingProvider:
        name = "测试模型"
        model = "example-chat"

        async def stream(
            self, messages: list[Message]
        ) -> AsyncGenerator[StreamEvent, None]:
            requests.append(messages)
            yield StreamEvent(text="收到")
            yield StreamEvent(done=True)

        async def aclose(self) -> None:
            pass

    monkeypatch.setattr(select, "new_provider", lambda _config: RecordingProvider())
    config = ProviderConfig("测试模型", "openai", "placeholder-key", "example-chat")
    app = ZhiswayApp([config])

    async def run() -> None:
        async with app.run_test(size=(44, 24)) as pilot:
            composer = app.query_one("#input", ChatInput)
            await pilot.press("a", newline_key, "b")
            assert composer.text == "a\nb"
            assert not requests

            await pilot.press("enter")
            assert composer.text == ""
            assert requests == [[Message("user", "a\nb")]]

    asyncio.run(run())
