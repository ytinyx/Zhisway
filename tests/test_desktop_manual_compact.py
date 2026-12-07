import asyncio
import json
from threading import Event

import pytest

pytest.importorskip("fastapi")
from desktop_support import configure, new_session, poll, register, submit
from fastapi.testclient import TestClient
from test_context_runtime import _SUMMARY
from test_hook_config import put, rule

from zhisway.desktop_api.app import create_app
from zhisway.hooks.engine import HookEngine
from zhisway.hooks.events import Event as HookEvent
from zhisway.llm import ProviderError, StreamEvent
from zhisway.session import SessionWriter


class CompactModel:
    name = model = "fixture"

    def __init__(self):
        self.requests = []
        self.compaction = "success"

    async def stream(self, request):
        self.requests.append(request)
        if request.purpose == "compact":
            if self.compaction == "pause":
                await asyncio.Event().wait()
            if self.compaction == "error":
                error = ProviderError("protocol")
                error.args = ("fixture failure local-only-placeholder",)
                yield StreamEvent(err=error)
                return
            output = _SUMMARY
        elif request.purpose != "chat":
            output = "[]"
        else:
            user = request.messages[-1].content
            output = (
                user + " answer " + "x" * 8000 if user.startswith("old ") else "answer"
            )
        yield StreamEvent(text=output, done=True, finish_reason="stop")

    async def aclose(self):
        pass


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    configure(tmp_path)
    model = CompactModel()
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda *_a, **_k: model
    )

    def open_client():
        return TestClient(
            create_app("desktop-token", profile_dir=tmp_path / "profile"),
            headers={"Authorization": "Bearer desktop-token"},
        )

    return open_client, model


def finish(client, run):
    return poll(client, run, lambda snapshot: snapshot["status"] == "finished")


def seed(client, session, count):
    for index in range(count):
        assert (
            finish(client, submit(client, session, f"old {index}", f"seed-{index}"))[
                "outcome"
            ]
            == "success"
        )


def compact_details(timeline):
    return [event["detail"] for event in timeline if event["type"] == "compact"]


def archive_rows(root):
    [archive] = root.rglob("conversation.jsonl")
    return [
        json.loads(line) for line in archive.read_text(encoding="utf-8").splitlines()
    ]


def test_manual_compact_replaces_model_context_and_keeps_original_archive(
    desktop, tmp_path
):
    open_client, model = desktop
    with open_client() as client:
        sessions = register(client, tmp_path)
        session = new_session(client, sessions)
        seed(client, session, 9)
        before = archive_rows(tmp_path)

        run = submit(client, session, " /c\n", "compact", mode="plan")
        result = finish(client, run)

        assert result["operation"] == "compact"
        assert result["outcome"] == "success"
        assert result["saved"]
        assert not result["changes"]
        assert not result["effects_possible"]
        assert [event["type"] for event in result["timeline"]] == ["compact", "compact"]
        started, complete = compact_details(result["timeline"])
        assert started["trigger"] == complete["trigger"] == "manual"
        assert started.get("outcome") is None and started["after_tokens"] is None
        assert complete["outcome"] == "success"
        assert 0 < complete["after_tokens"] < complete["before_tokens"]
        assert complete["before_tokens"] == started["before_tokens"]

        replay = client.get(run + "/events").text
        events = [
            json.loads(line[6:])
            for line in replay.splitlines()
            if line.startswith("data: ")
        ]
        assert [event["type"] for event in events] == [
            "run.started",
            "compact",
            "compact",
            "run.finished",
        ]
        assert compact_details(events) == [started, complete]
        history = client.get(session).json()["history"]
        assert [entry["content"] for entry in history if entry["role"] == "user"] == [
            f"old {index}" for index in range(9)
        ]
        after = archive_rows(tmp_path)
        assert after[:-1] == before
        assert after[-1]["type"] == "compact"
        assert after[-1]["messages"][0]["content"].startswith("## 历史会话摘要")
        [compact] = [
            request for request in model.requests if request.purpose == "compact"
        ]
        assert not compact.tools

        assert submit(client, session, " /c\n", "compact", mode="plan") == run

    with open_client() as restarted:
        restored = register(restarted, tmp_path) + "/" + session.rsplit("/", 1)[1]
        history = restarted.get(restored).json()["history"]
        assert history[0]["kind"] == "compact_summary"
        assert history[0]["role"] == "user"
        assert all("kind" not in item for item in history[1:])
        assert (
            finish(restarted, submit(restarted, restored, "follow-up", "next"))[
                "outcome"
            ]
            == "success"
        )
        assert restarted.get(restored).json()["history"][0]["kind"] == "compact_summary"
    inference = next(
        request for request in reversed(model.requests) if request.purpose == "chat"
    )
    assert inference.messages[0].content.startswith("## 历史会话摘要")
    assert "此前用代号青禾沟通" in inference.messages[0].content
    assert not any(
        message.content.startswith("old 0 answer") for message in inference.messages
    )
    assert inference.messages[-1].content == "follow-up"


def test_restored_compact_history_marks_the_generated_bridge(desktop, tmp_path):
    open_client, _ = desktop
    with open_client() as client:
        session = new_session(client, register(client, tmp_path))
        seed(client, session, 1)
        assert (
            finish(client, submit(client, session, "/compact", "compact"))["outcome"]
            == "success"
        )

    with open_client() as restarted:
        restored = register(restarted, tmp_path) + "/" + session.rsplit("/", 1)[1]
        summary, bridge, original_user, original_assistant = restarted.get(
            restored
        ).json()["history"]

    assert summary["kind"] == "compact_summary"
    assert bridge["kind"] == "compact_bridge" and bridge["role"] == "assistant"
    assert "kind" not in original_user and "kind" not in original_assistant


def test_manual_compact_resuming_long_history_summarizes_once(desktop, tmp_path):
    open_client, model = desktop
    with open_client() as client:
        session = new_session(client, register(client, tmp_path))
        seed(client, session, 9)

    config = tmp_path / ".zhisway" / "config.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "    context_window: 50000\n",
        encoding="utf-8",
    )
    with open_client() as restarted:
        restored = register(restarted, tmp_path) + "/" + session.rsplit("/", 1)[1]
        result = finish(restarted, submit(restarted, restored, "/compact", "compact"))

    assert result["outcome"] == "success"
    assert (
        len([request for request in model.requests if request.purpose == "compact"])
        == 1
    )
    assert len([row for row in archive_rows(tmp_path) if row["type"] == "compact"]) == 1


def test_stopping_manual_compact_preserves_live_model_context(desktop, tmp_path):
    open_client, model = desktop
    model.compaction = "pause"
    with open_client() as client:
        session = new_session(client, register(client, tmp_path))
        seed(client, session, 1)
        before = archive_rows(tmp_path)
        run = submit(client, session, "/compact", "compact")
        in_progress = poll(
            client, run, lambda snapshot: compact_details(snapshot["timeline"])
        )
        assert in_progress["operation"] == "compact"
        response = client.post(
            session + "/runs",
            json={"text": "too soon", "model_id": 0, "request_id": "busy"},
        )
        assert response.status_code == 409
        assert response.json()["code"] == "busy"
        assert client.post(run + "/stop").status_code == 200
        result = finish(client, run)

        assert result["outcome"] == "cancelled"
        assert (
            not result["message"]
            and not result["changes"]
            and not result["effects_possible"]
        )
        started, stopped = compact_details(result["timeline"])
        assert stopped["outcome"] == "cancelled" and not stopped.get("error")
        assert stopped["before_tokens"] == started["before_tokens"]
        assert stopped["after_tokens"] is None
        assert archive_rows(tmp_path) == before

        assert (
            finish(client, submit(client, session, "next", "next"))["outcome"]
            == "success"
        )
        assert model.requests[-1].messages[0].content == "old 0"


@pytest.mark.parametrize("pause_at", [HookEvent.PRE_COMPACT, HookEvent.POST_COMPACT])
def test_compaction_hooks_settle_cancellation_at_archive_commit(
    desktop, tmp_path, monkeypatch, pause_at
):
    open_client, model = desktop
    put(
        tmp_path,
        [
            rule("submit", "UserPromptSubmit"),
            rule("before", "PreCompact"),
            rule("after", "PostCompact"),
        ],
    )
    entered = Event()
    dispatch = HookEngine.dispatch
    called = []

    async def pause_at_hook(self, event, *args, **kwargs):
        called.append(event)
        if event is pause_at:
            entered.set()
            await asyncio.Event().wait()
        return await dispatch(self, event, *args, **kwargs)

    monkeypatch.setattr(HookEngine, "dispatch", pause_at_hook)
    with open_client() as client:
        session = new_session(client, register(client, tmp_path))
        seed(client, session, 1)
        before = archive_rows(tmp_path)
        called.clear()
        run = submit(client, session, "/compact", "compact")
        assert entered.wait(5)
        assert client.post(run + "/stop").status_code == 200
        result = finish(client, run)

    assert HookEvent.USER_PROMPT_SUBMIT not in called
    assert HookEvent.PRE_COMPACT in called
    if pause_at is HookEvent.PRE_COMPACT:
        assert result["outcome"] == "cancelled"
        assert not result["message"]
        assert all(request.purpose != "compact" for request in model.requests)
        assert archive_rows(tmp_path) == before
    else:
        assert result["outcome"] == "success"
        assert compact_details(result["timeline"])[-1]["after_tokens"] is not None
        assert archive_rows(tmp_path)[-1]["type"] == "compact"


def test_manual_compact_reports_unsaved_summary(desktop, tmp_path, monkeypatch):
    open_client, _ = desktop
    write = SessionWriter._write

    def reject_summary(self, record):
        if record.kind == "compact":
            raise OSError
        return write(self, record)

    monkeypatch.setattr(SessionWriter, "_write", reject_summary)
    with open_client() as client:
        session = new_session(client, register(client, tmp_path))
        seed(client, session, 1)
        run = submit(client, session, "/compact", "compact")
        result = finish(client, run)

        assert result["outcome"] == "success" and not result["saved"]
        assert any(
            "会话存档不可用" in event["message"]
            for event in result["timeline"]
            if event["type"] == "notice"
        )
        assert client.get("/v1/runtime").json()["unsaved"]
    assert not any(row["type"] == "compact" for row in archive_rows(tmp_path))


def test_manual_compact_sanitizes_provider_failure(desktop, tmp_path):
    open_client, model = desktop
    model.compaction = "error"
    with open_client() as client:
        session = new_session(client, register(client, tmp_path))
        seed(client, session, 1)
        before = archive_rows(tmp_path)
        run = submit(client, session, "/compact", "compact")
        result = finish(client, run)

        assert result["outcome"] == "error"
        assert "local-only-placeholder" not in json.dumps(result)
        error = compact_details(result["timeline"])[-1]
        assert error["outcome"] == "error" and error["after_tokens"] is None
        assert "[redacted]" in error["error"]
        assert result["message"] == error["error"]
        assert archive_rows(tmp_path) == before


def test_empty_manual_compact_reports_no_history_without_model_request(
    desktop, tmp_path
):
    open_client, model = desktop
    with open_client() as client:
        session = new_session(client, register(client, tmp_path))
        run = submit(client, session, "/compact", "compact")
        result = finish(client, run)

        assert result["outcome"] == "error"
        assert "没有可摘要的历史" in result["message"]
        assert compact_details(result["timeline"])[-1]["error"] == result["message"]
        assert not model.requests
        assert not archive_rows(tmp_path)


@pytest.mark.parametrize("text", ["/compact extra", "/c\nextra"])
def test_compact_rejects_arguments_instead_of_sending_a_chat(desktop, tmp_path, text):
    open_client, model = desktop
    with open_client() as client:
        session = new_session(client, register(client, tmp_path))
        response = client.post(
            session + "/runs",
            json={"text": text, "model_id": 0, "request_id": "invalid"},
        )

        assert response.status_code == 400
        assert response.json()["code"] == "compact_arguments"
        assert not model.requests


@pytest.mark.parametrize("text", ["/compact/file.txt", r"/c\release.txt", "//compact"])
def test_compact_lookalikes_continue_as_chat(desktop, tmp_path, text):
    open_client, model = desktop
    with open_client() as client:
        session = new_session(client, register(client, tmp_path))
        result = finish(client, submit(client, session, text))

        assert result.get("operation") is None
        assert result["outcome"] == "success"
        assert result["timeline"][0]["text"] == text
        [request] = model.requests
        assert request.purpose == "chat" and request.messages[-1].content == text


def test_manual_subagent_accepts_compact_as_task_text(desktop, tmp_path):
    open_client, model = desktop
    with open_client() as client:
        session = new_session(client, register(client, tmp_path))
        result = finish(
            client, submit(client, session, "/compact", subagent_type="explore")
        )

    assert result.get("operation") is None
    assert result["outcome"] == "success"
    assert result["timeline"][0]["text"] == "/compact"
    assert model.requests[0].purpose == "subagent"
    assert any("/compact" in message.content for message in model.requests[0].messages)
