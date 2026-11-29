import asyncio

import pytest
from rich.text import Text
from textual.drivers.headless_driver import HeadlessDriver
from textual.widgets import RichLog

from zhisway.config import ProviderConfig
from zhisway.llm import StreamEvent
from zhisway.tui import app, select, view


class WaitingProvider:
    name = "测试模型"
    model = "example-chat"

    async def stream(self, _messages):
        yield StreamEvent(text="未完成回复")
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        pass


@pytest.mark.parametrize("mode", ["selecting", "idle", "streaming"])
def test_ctrl_c_leaves_prompt_after_visible_history(monkeypatch, mode) -> None:
    exit_rows: list[int] = []
    monkeypatch.setattr(app, "NoAltScreenDriver", HeadlessDriver, raising=False)
    monkeypatch.setattr(
        HeadlessDriver,
        "set_exit_row",
        lambda _driver, row: exit_rows.append(row),
        raising=False,
    )
    monkeypatch.setattr(select, "new_provider", lambda _config: WaitingProvider())
    config = ProviderConfig("测试模型", "openai", "placeholder-key", "example-chat")
    zhisway = app.ZhiswayApp([config, config] if mode == "selecting" else [config])

    async def run() -> None:
        async with zhisway.run_test(size=(80, 24)) as pilot:
            expected = 0
            if mode != "selecting":
                log = zhisway.query_one("#log", RichLog)
                log.write(Text("已完成的回复"))
                if mode == "streaming":
                    for index in range(30):
                        log.write(Text(f"历史 {index}"))
                    await zhisway.submit("中途退出")
                await pilot.pause()

                area = log.scrollable_content_region
                if mode == "streaming":
                    assert zhisway.cur_reply == "未完成回复"
                    expected = area.bottom
                    assert expected <= zhisway.query_one("#streaming-area").region.y
                else:
                    assert len(log.lines) < area.height
                    expected = area.y + len(log.lines)

            await pilot.press("ctrl+c")
            assert exit_rows == [expected]

    asyncio.run(run())


def test_driver_erases_only_from_prompt_row_and_flushes(monkeypatch) -> None:
    writes: list[str] = []
    monkeypatch.setattr(
        view.TerminalDriver,
        "stop_application_mode",
        lambda _driver: writes.append("restore application mode"),
    )
    monkeypatch.setattr(
        view.TerminalDriver, "write", lambda _driver, data: writes.append(data)
    )
    monkeypatch.setattr(
        view.TerminalDriver, "flush", lambda _driver: writes.append("flush")
    )
    driver = object.__new__(view.NoAltScreenDriver)
    driver.set_exit_row(7)
    driver.stop_application_mode()

    assert writes == ["restore application mode", "\x1b[0m\x1b[8;1H\x1b[J", "flush"]
