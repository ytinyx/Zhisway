import asyncio
import json

import pytest
from test_commands_tui import displayed, make_app

from zhisway.llm import StreamEvent, ToolCall
from zhisway.permission import Mode
from zhisway.session import load_session
from zhisway.tool import new_default_registry
from zhisway.tool.file_history import FileHistory
from zhisway.tui.dialogs import ConfirmAction


async def record_two_rounds(app, provider):
    async def scripted(request):
        provider.requests.append(request)
        last = request.messages[-1]
        if last.role == "user":
            label = "first" if "第一轮" in last.content else "second"
            yield StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCall(
                        label,
                        "write_file",
                        json.dumps(
                            {
                                "path": f"{label}.txt",
                                "content": label,
                            }
                        ),
                    ),
                ],
            )
        else:
            yield StreamEvent(text="已保存。", done=True)

    provider.stream = scripted
    app.mode = Mode.BYPASS
    for question in ("第一轮项目修改", "第二轮项目修改"):
        await app.submit(question)
        await asyncio.wait_for(app._stream_task, 3)


@pytest.mark.parametrize("mode", ["files", "conversation", "both"])
def test_three_modes_change_the_correct_axis_after_restart(tmp_path, monkeypatch, mode):
    app, provider, original = make_app(
        tmp_path, monkeypatch, registry=new_default_registry(tmp_path)
    )

    async def scenario():
        async with app.run_test(size=(90, 30)) as pilot:
            await record_two_rounds(app, provider)
            checkpoints = load_session(original).checkpoints
            assert len(checkpoints) == 2 and (tmp_path / "second.txt").exists()
            await app.submit(f"/rewind {checkpoints[-1].identifier} {mode}")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmAction)
            await pilot.click("#confirm-apply")
            for _ in range(20):
                if "已回退" in displayed(app):
                    break
                await pilot.pause(0.05)
            assert "已回退" in displayed(app)
        restarted, _, _ = make_app(tmp_path, monkeypatch)
        async with restarted.run_test(size=(90, 30)):
            await restarted.submit(f"/session resume {original.session_id}")
            await asyncio.wait_for(restarted._resume_task, 3)
            texts = [m.content for m in restarted.conv.messages() if m.role == "user"]
            assert texts[0] == "第一轮项目修改"
            assert ("第二轮项目修改" in texts) == (mode == "files")
            assert (tmp_path / "first.txt").read_text() == "first"
            assert (tmp_path / "second.txt").exists() == (mode == "conversation")

    asyncio.run(scenario())


def test_confirm_rechecks_versions_and_permission(tmp_path, monkeypatch):
    app, provider, session = make_app(
        tmp_path, monkeypatch, registry=new_default_registry(tmp_path)
    )

    async def scenario():
        async with app.run_test(size=(90, 30)) as pilot:
            await record_two_rounds(app, provider)
            checkpoint = load_session(session).checkpoints[-1].identifier
            await app.submit(f"/rewind {checkpoint} both")
            await pilot.pause()
            (tmp_path / "second.txt").write_text("external")
            await pilot.click("#confirm-apply")
            for _ in range(20):
                if "外部" in displayed(app):
                    break
                await pilot.pause(0.05)
            assert "外部" in displayed(app)
            assert (tmp_path / "second.txt").read_text() == "external"
            assert "第二轮项目修改" in [m.content for m in app.conv.messages()]
            await app.submit("/rewind")
            assert checkpoint in displayed(app)
            assert not isinstance(app.screen, ConfirmAction)

    asyncio.run(scenario())


def test_retry_keeps_the_overview_read_only(tmp_path, monkeypatch):
    app, provider, session = make_app(
        tmp_path, monkeypatch, registry=new_default_registry(tmp_path)
    )

    class Interrupted(BaseException):
        pass

    def interrupt():
        raise Interrupted

    async def scenario():
        async with app.run_test(size=(90, 30)):
            await record_two_rounds(app, provider)
            checkpoint = load_session(session).checkpoints[-1]
            history = FileHistory(session)
            with pytest.raises(Interrupted):
                await asyncio.to_thread(
                    history.rewind,
                    history.preview(checkpoint.file_head),
                    "c" * 32,
                    interrupt,
                )
            target = tmp_path / "second.txt"
            assert not target.exists()
            await app.submit("/rewind")
            assert "/rewind retry" in displayed(app)
            assert not target.exists() and history.pending.is_file()
            await app.submit("/rewind retry")
            assert target.read_text() == "second"
            assert not history.pending.exists()

    asyncio.run(scenario())


def test_changed_permission_blocks_confirmed_rewind(tmp_path, monkeypatch):
    app, provider, session = make_app(
        tmp_path, monkeypatch, registry=new_default_registry(tmp_path)
    )

    async def scenario():
        async with app.run_test(size=(90, 30)) as pilot:
            await record_two_rounds(app, provider)
            point = load_session(session).checkpoints[-1].identifier
            await app.submit(f"/rewind {point} both")
            await pilot.pause()
            app.mode = Mode.PLAN
            await pilot.click("#confirm-apply")
            for _ in range(20):
                if "计划模式" in displayed(app):
                    break
                await pilot.pause(0.05)
            assert "计划模式" in displayed(app)
            assert (tmp_path / "second.txt").exists()
            assert not load_session(session).committed_rewinds

    asyncio.run(scenario())
