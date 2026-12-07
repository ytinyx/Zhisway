import json
import time

import httpx
import pytest
from openai import AsyncOpenAI

pytest.importorskip("fastapi")

from desktop_support import configure, new_session, poll, register, submit
from test_agent import _openai_stream
from test_context_runtime import _SUMMARY
from test_desktop_lifecycle import client

from zhisway.llm import openai_provider


def model_replies(monkeypatch, *replies):
    remaining = iter(replies)

    def respond(request):
        reply = next(remaining)
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(
            200, content=reply, headers={"content-type": "text/event-stream"}
        )

    monkeypatch.setattr(
        openai_provider,
        "AsyncOpenAI",
        lambda **options: AsyncOpenAI(
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
            **options,
        ),
    )


def trace_path(run):
    return run.split("/sessions/", 1)[0] + "/run-traces/" + run.rsplit("/", 1)[-1]


def get_trace(http, run):
    response = http.get(trace_path(run))
    assert response.status_code == 200
    return response.json()


def test_desktop_trace_records_real_model_tool_and_approval_steps(
    tmp_path, monkeypatch
):
    configure(tmp_path)
    model_replies(
        monkeypatch,
        _openai_stream(
            pieces=[
                (0, "missing-call", "read_file", '{"path":"absent.txt"}'),
                (
                    1,
                    "write-call",
                    "write_file",
                    '{"path":"created.txt","content":"private-file-body"}',
                ),
            ],
            reason="tool_calls",
        ),
        _openai_stream(text="side reply"),
        _openai_stream(text="private-model-answer"),
    )
    with client() as http:
        sessions = register(http, tmp_path)
        session = new_session(http, sessions)
        fork = http.post(
            session + "/side-chats",
            json={"request_id": "fork", "role": "explore", "model_id": 0},
        )
        fork.raise_for_status()
        run = submit(http, session, "private-user-question")
        snapshot = poll(http, run, lambda value: value["pending"])
        pending = get_trace(http, run)
        assert [step["kind"] for step in pending["steps"]] == [
            "model",
            "tool",
            "tool",
            "approval",
        ]
        side_run = submit(http, sessions + "/" + fork.json()["id"], "side question")
        assert (
            poll(http, side_run, lambda value: value["status"] == "finished")["outcome"]
            == "success"
        )
        side_trace = get_trace(http, side_run)
        assert side_trace["session_id"] == fork.json()["id"]
        assert [step["kind"] for step in side_trace["steps"]] == ["model"]
        assert side_trace["steps"][0]["continuation"] is False
        time.sleep(0.015)
        approval_id = snapshot["pending"][0]["id"]
        http.post(
            run + "/approvals/" + approval_id, json={"decision": "allow"}
        ).raise_for_status()
        final = poll(http, run, lambda value: value["status"] == "finished")
        trace = get_trace(http, run)

    assert final["outcome"] == "success"
    assert trace["status"] == "success"
    assert trace["duration_ms"] == final["elapsed_ms"]
    assert (tmp_path / "created.txt").read_text() == "private-file-body"
    first, read, write, approval, continuation = trace["steps"]
    assert (first["kind"], first["name"], first["purpose"], first["continuation"]) == (
        "model",
        "fixture",
        "chat",
        False,
    )
    assert (read["kind"], read["name"], read["target"], read["status"]) == (
        "tool",
        "read_file",
        "absent.txt",
        "failed",
    )
    assert "文件" in read["error"]
    assert (write["kind"], write["name"], write["target"], write["status"]) == (
        "tool",
        "write_file",
        "created.txt",
        "success",
    )
    assert (approval["kind"], approval["name"], approval["status"]) == (
        "approval",
        "write_file",
        "success",
    )
    assert approval["duration_ms"] >= 10
    assert (
        continuation["kind"],
        continuation["purpose"],
        continuation["continuation"],
    ) == ("model", "chat", True)
    assert all(isinstance(step["duration_ms"], int) for step in trace["steps"])
    serialized = json.dumps(trace)
    assert "private-" not in serialized
    assert "missing-call" not in serialized
    assert "write-call" not in serialized


def test_desktop_trace_records_provider_stage_without_error_body(tmp_path, monkeypatch):
    configure(tmp_path)
    model_replies(
        monkeypatch,
        httpx.Response(401, json={"error": {"message": "provider-private-body"}}),
    )
    with client() as http:
        run = submit(http, new_session(http, register(http, tmp_path)), "failure")
        snapshot = poll(http, run, lambda value: value["status"] == "finished")
        trace = get_trace(http, run)

    assert snapshot["outcome"] == "error"
    assert trace["status"] == "error"
    (model,) = trace["steps"]
    assert (model["status"], model["error"], model["error_stage"]) == (
        "failed",
        "auth",
        "waiting",
    )
    assert "provider-private-body" not in json.dumps(trace)


def test_desktop_trace_keeps_continuation_across_emergency_compaction(
    tmp_path, monkeypatch
):
    configure(tmp_path)
    model_replies(
        monkeypatch,
        *[_openai_stream(text="past answer " + "x" * 3000)] * 8,
        _openai_stream(
            pieces=[(0, "read-call", "read_file", '{"path":"absent.txt"}')],
            reason="tool_calls",
        ),
        httpx.Response(400, json={"error": {"code": "context_length_exceeded"}}),
        _openai_stream(text=_SUMMARY),
        _openai_stream(text="reply after compacting"),
    )
    with client() as http:
        sessions = register(http, tmp_path)
        parent = new_session(http, sessions)
        fork = http.post(
            parent + "/side-chats",
            json={"request_id": "fork", "role": "explore", "model_id": 0},
        )
        fork.raise_for_status()
        session = sessions + "/" + fork.json()["id"]
        for index in range(8):
            past = submit(http, session, "past question " + "x" * 6000, f"seed-{index}")
            assert (
                poll(http, past, lambda value: value["status"] == "finished")["outcome"]
                == "success"
            )
        run = submit(http, session, "read and answer")
        snapshot = poll(http, run, lambda value: value["status"] == "finished")
        trace = get_trace(http, run)

    assert snapshot["outcome"] == "success"
    assert [
        (step["purpose"], step["status"], step["continuation"])
        for step in trace["steps"]
        if step["kind"] == "model"
    ] == [
        ("chat", "success", False),
        ("chat", "failed", True),
        ("compact", "success", False),
        ("chat", "success", True),
    ]


def test_desktop_trace_settles_pending_steps_on_stop(tmp_path, monkeypatch):
    configure(tmp_path)
    model_replies(
        monkeypatch,
        _openai_stream(
            pieces=[
                (
                    0,
                    "write-call",
                    "write_file",
                    '{"path":"skipped.txt","content":"data"}',
                )
            ],
            reason="tool_calls",
        ),
        _openai_stream(text="next run"),
    )
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "cancel")
        poll(http, run, lambda value: value["pending"])
        assert [step["status"] for step in get_trace(http, run)["steps"]] == [
            "success",
            "running",
            "running",
        ]
        http.post(run + "/stop").raise_for_status()
        assert (
            poll(http, run, lambda value: value["status"] == "finished")["outcome"]
            == "cancelled"
        )

        next_run = submit(http, session, "continue", "next")
        assert (
            poll(http, next_run, lambda value: value["status"] == "finished")["outcome"]
            == "success"
        )
        trace = get_trace(http, run)
        assert trace["status"] == "cancelled"
        assert [step["status"] for step in trace["steps"]] == [
            "success",
            "cancelled",
            "cancelled",
        ]
        (next_model,) = get_trace(http, next_run)["steps"]
        assert next_model["kind"] == "model"
        assert next_model["continuation"] is False

    assert not (tmp_path / "skipped.txt").exists()


def test_desktop_trace_keeps_direct_subagent_request_in_its_run(tmp_path, monkeypatch):
    configure(tmp_path)
    model_replies(
        monkeypatch,
        _openai_stream(
            pieces=[(0, "read-call", "read_file", '{"path":"absent.txt"}')],
            reason="tool_calls",
        ),
        _openai_stream(text="child reply"),
    )
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "inspect workspace", subagent_type="explore")
        snapshot = poll(http, run, lambda value: value["status"] == "finished")
        trace = get_trace(http, run)

    assert snapshot["outcome"] == "success"
    assert trace["operation"] == "subagent"
    tool, model, continuation = trace["steps"]
    assert (tool["kind"], tool["name"], tool["status"]) == ("tool", "agent", "success")
    assert (model["kind"], model["purpose"], model["continuation"]) == (
        "model",
        "subagent",
        False,
    )
    assert (
        continuation["kind"],
        continuation["purpose"],
        continuation["continuation"],
    ) == ("model", "subagent", True)
