import asyncio
import json
from threading import local

import pytest

pytest.importorskip("fastapi")
from desktop_support import new_session, poll, register, submit
from fastapi.testclient import TestClient
from test_context_runtime import _SUMMARY

from zhisway.desktop_api.app import create_app
from zhisway.llm import Message, ProviderError, StreamEvent, ToolCall, Usage
from zhisway.session import Record, SessionContext, SessionWriter
from zhisway.session import writer as session_writer


class Model:
    async def aclose(self):
        pass

    def __init__(self, config):
        self.name, self.model = config.name, config.model

    async def stream(self, request):
        if request.purpose == "compact":
            yield StreamEvent(
                text=_SUMMARY,
                usage=Usage(35, 15),
                done=True,
                finish_reason="stop",
            )
            return
        if request.purpose != "chat":
            yield StreamEvent(text="[]", done=True, finish_reason="stop")
            return
        question = next(
            m.content for m in reversed(request.messages) if m.role == "user"
        )
        await asyncio.sleep(0.01)
        if question == "error":
            yield StreamEvent(err=ProviderError("request"))
        elif request.messages[-1].role != "tool" and question in {"stats", "no usage"}:
            yield StreamEvent(
                usage=Usage(
                    100,
                    5,
                    cache_read=40,
                    cache_read_reported=True,
                    input_includes_cache=True,
                ),
                tool_calls=[
                    ToolCall(
                        "read-" + question.replace(" ", "-"),
                        "read_file",
                        '{"path":"note.txt"}',
                    )
                ],
                done=True,
                finish_reason="tool_calls",
            )
        else:
            yield StreamEvent(text="answer")
            await asyncio.sleep(0.01)
            usage = Usage(
                200,
                20,
                cache_read=80,
                cache_read_reported=True,
                input_includes_cache=True,
            )
            if question == "no usage":
                usage = None
            elif question == "unknown cache":
                usage = Usage(400, 25)
            yield StreamEvent(usage=usage, done=True, finish_reason="stop")


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    (tmp_path / "note.txt").write_text("fixture", encoding="utf-8")
    config = tmp_path / ".zhisway" / "config.yaml"
    config.parent.mkdir()
    config.write_text(
        "providers:\n"
        "  - {name: first, protocol: openai, model: first-id, context_window: 50000, api_key: placeholder}\n"
        "  - {name: second, protocol: openai, model: second-id, context_window: 100000, api_key: placeholder}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda config, **_: Model(config)
    )

    def open_client():
        return TestClient(
            create_app("desktop-token", profile_dir=tmp_path / "profile"),
            headers={"Authorization": "Bearer desktop-token"},
        )

    return open_client


def finish(client, run):
    return poll(client, run, lambda snapshot: snapshot["status"] == "finished")


def test_conversation_stats_use_final_request_and_survive_replay_and_restart(
    desktop, tmp_path
):
    with desktop() as client:
        session = new_session(client, register(client, tmp_path))
        assert client.get(session).json()["stats"]["completed_turns"] == 0
        run = submit(client, session, "stats")
        result = finish(client, run)
        assert result["outcome"] == "success"
        stats = result["stats"]
        assert stats["completed_turns"] == 1
        assert stats["recorded_calls"] == 2
        assert stats["total_tokens"] == 325
        assert stats["input_tokens"] == 300 and stats["output_tokens"] == 25
        assert stats["cached_input_tokens"] == 120
        assert stats["uncached_input_tokens"] == 180
        assert stats["cache_hit_rate"] == pytest.approx(0.4)
        assert stats["latest_reply_context_window_tokens"] == 50000
        assert stats["latest_reply_input_tokens"] == 200
        assert stats["latest_reply_context_usage_rate"] == pytest.approx(0.004)
        assert stats["last_request_model"] == "first-id"
        assert stats["model_seconds"] > 0
        assert stats["tool_seconds"] > 0
        assert stats["average_first_token_seconds"] > 0
        assert stats["latest_reply_tokens_per_second"] > 0
        events = [
            json.loads(line[6:])
            for line in client.get(run + "/events").text.splitlines()
            if line.startswith("data: ")
        ]
        assert events[-1]["type"] == "run.finished" and events[-1]["stats"] == stats
        assert client.get(session).json()["stats"] == stats

        failed = finish(client, submit(client, session, "error", "failed", model_id=1))
        assert failed["outcome"] == "error"
        assert failed["stats"]["completed_turns"] == 1
        assert failed["stats"]["last_request_model"] == "second-id"
        assert (
            failed["stats"]["latest_reply_tokens_per_second"]
            == stats["latest_reply_tokens_per_second"]
        )
        assert failed["stats"]["latest_reply_context_window_tokens"] == 50000
        assert failed["stats"]["total_tokens"] == 325
        assert client.get(session).json()["stats"] == failed["stats"]

    with desktop() as client:
        session = register(client, tmp_path) + "/" + session.rsplit("/", 1)[1]
        assert client.get(session).json()["stats"] == failed["stats"]
        unknown_cache = finish(
            client,
            submit(client, session, "unknown cache", "unknown-cache", model_id=1),
        )["stats"]
        assert unknown_cache["total_tokens"] == 750
        assert unknown_cache["cache_hit_rate"] == pytest.approx(0.4)
        assert unknown_cache["latest_reply_context_window_tokens"] == 100000
        missing = finish(client, submit(client, session, "no usage", "missing"))[
            "stats"
        ]
        assert missing["completed_turns"] == 3
        assert missing["total_tokens"] == 855
        assert missing["latest_reply_input_tokens"] is None
        assert missing["latest_reply_tokens_per_second"] is None
        assert missing["latest_reply_context_usage_rate"] is None


def test_legacy_session_stats_recover_counts_without_inventing_cache(desktop, tmp_path):
    session = SessionContext.create(tmp_path)
    writer = SessionWriter.open(session)
    writer.append(Record("message", Message("user", "before upgrade"), "old-turn"))
    writer.append(Record("usage", usage=Usage(90, 12)))
    writer.append(
        Record("message", Message("assistant", "answer"), "old-turn", outcome="success")
    )
    asyncio.run(writer.aclose())

    with desktop() as client:
        sessions = register(client, tmp_path)
        response = client.get(sessions + "/" + session.session_id)
        response.raise_for_status()
        stats = response.json()["stats"]
        assert stats["completed_turns"] == 1
        assert stats["total_tokens"] == 102
        assert stats["cache_hit_rate"] is None
        assert stats["latest_reply_tokens_per_second"] is None
        assert stats["latest_reply_context_usage_rate"] is None


def test_failed_stats_append_keeps_the_saved_reply(desktop, tmp_path, monkeypatch):
    encode = session_writer._encode
    fsync = session_writer.os.fsync
    active = local()
    failed = False

    def observe_record(record, secrets):
        active.kind = record.kind
        return encode(record, secrets)

    def fail_stats_once(fd):
        nonlocal failed
        if getattr(active, "kind", None) == "usage_metrics" and not failed:
            failed = True
            raise OSError("fixture statistics append failure")
        fsync(fd)

    monkeypatch.setattr(session_writer, "_encode", observe_record)
    monkeypatch.setattr(session_writer.os, "fsync", fail_stats_once)
    with desktop() as client:
        session = new_session(client, register(client, tmp_path))
        result = finish(client, submit(client, session, "stats"))
        assert failed
        assert result["outcome"] == "success"
        assert result["saved"]
        next_result = finish(client, submit(client, session, "unknown cache", "next"))
        assert next_result["outcome"] == "success"
        assert next_result["saved"]
        assert result["stats"]["completed_turns"] == 1
        assert result["stats"]["total_tokens"] == 325
        assert result["stats"]["latest_reply_tokens_per_second"] is None

    with desktop() as client:
        session = register(client, tmp_path) + "/" + session.rsplit("/", 1)[1]
        assert client.get(session).json()["stats"]["completed_turns"] == 2


def test_compaction_counts_reported_tokens_without_replacing_reply_metrics(
    desktop, tmp_path
):
    with desktop() as client:
        session = new_session(client, register(client, tmp_path))
        before = finish(client, submit(client, session, "stats"))["stats"]
        compact = finish(client, submit(client, session, "/compact", "compact"))
        assert compact["outcome"] == "success"
        after = compact["stats"]
        assert after["total_tokens"] == before["total_tokens"] + 50
        assert after["recorded_calls"] == before["recorded_calls"] + 1
        assert after["completed_turns"] == before["completed_turns"]
        assert after["cache_hit_rate"] == before["cache_hit_rate"]
        assert (
            after["latest_reply_tokens_per_second"]
            == before["latest_reply_tokens_per_second"]
        )
        assert (
            after["latest_reply_context_usage_rate"]
            == before["latest_reply_context_usage_rate"]
        )
        assert client.get(session).json()["stats"] == after
