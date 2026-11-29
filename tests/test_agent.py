import asyncio
import json

import httpx2 as httpx

from zhisway.config import ProviderConfig
from zhisway.llm import Message, ToolCall, ToolResult
from zhisway.tool import new_default_registry

_PREFACE = "让我读一下。"
_QUESTION = "读取 notes/qinghe.txt 中的代号。"


def _sse(events):
    return "".join(
        f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
        for event in events
    ).encode()


def _anthropic_stream(text="", tools=(), *, reason="end_turn", stopped=True):
    events = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_stub",
                "type": "message",
                "role": "assistant",
                "model": "stub",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 12, "output_tokens": 0},
            },
        }
    ]
    for index, block in enumerate(
        ([("text", "", (text,))] if text else [])
        + [(name, call_id, fragments) for call_id, name, fragments in tools]
    ):
        name, call_id, fragments = block
        initial = (
            {"type": "text", "text": ""}
            if not call_id
            else {
                "type": "tool_use",
                "id": call_id,
                "name": name,
                "input": {},
            }
        )
        events.append(
            {"type": "content_block_start", "index": index, "content_block": initial}
        )
        for fragment in fragments:
            delta = (
                {"type": "input_json_delta", "partial_json": fragment}
                if call_id
                else {"type": "text_delta", "text": fragment}
            )
            events.append(
                {"type": "content_block_delta", "index": index, "delta": delta}
            )
        events.append({"type": "content_block_stop", "index": index})
    if stopped:
        events.extend(
            [
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": reason, "stop_sequence": None},
                    "usage": {"output_tokens": 5},
                },
                {"type": "message_stop"},
            ]
        )
    return _sse(events)


def _http_replies(replies, bodies):
    def handler(request):
        bodies.append(json.loads(request.content))
        next_reply = replies[len(bodies) - 1]
        if isinstance(next_reply, Exception):
            raise next_reply
        if callable(next_reply):
            next_reply = next_reply(bodies[-1])
        return httpx.Response(
            200, content=next_reply, headers={"content-type": "text/event-stream"}
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _anthropic_provider(monkeypatch, replies, bodies, *, call_log=None):
    from anthropic import AsyncAnthropic

    from zhisway.llm import anthropic_provider

    client = _http_replies(replies, bodies)
    monkeypatch.setattr(
        anthropic_provider,
        "AsyncAnthropic",
        lambda **kw: AsyncAnthropic(http_client=client, **kw),
    )
    return anthropic_provider.AnthropicProvider(
        ProviderConfig(
            "Messages", "anthropic", "stage02-placeholder-key", "stub", thinking=True
        ),
        call_log=call_log,
    )


def test_anthropic_tool_stream_and_replay(tmp_path, monkeypatch):
    bodies = []
    replies = [
        _anthropic_stream(
            _PREFACE,
            [
                ("use_read", "read_file", ('{"path":', '"notes/qinghe.txt"}')),
                ("use_missing", "read_file", ('{"path":"absent.txt"}',)),
            ],
            reason="tool_use",
        ),
        _anthropic_stream("**青禾**"),
        _anthropic_stream("普通回答"),
    ]
    provider = _anthropic_provider(monkeypatch, replies, bodies)
    definitions = new_default_registry(tmp_path).definitions()

    async def check():
        try:
            user = Message("user", _QUESTION)
            first = [event async for event in provider.stream([user], definitions)]
            assert "".join(event.text for event in first) == _PREFACE
            terminal = first[-1]
            assert terminal.done and terminal.finish_reason == "tool_use"
            assert [call.id for call in terminal.tool_calls] == [
                "use_read",
                "use_missing",
            ]
            assert json.loads(terminal.tool_calls[0].input) == {
                "path": "notes/qinghe.txt"
            }
            history = [
                user,
                Message("assistant", _PREFACE, tool_calls=terminal.tool_calls),
                Message(
                    "tool",
                    tool_results=[
                        ToolResult("use_read", "1\t代号=青禾"),
                        ToolResult("use_missing", "未找到", True),
                    ],
                ),
            ]
            replay = [event async for event in provider.stream(history, definitions)]
            assert "".join(event.text for event in replay) == "**青禾**"
            assert [event async for event in provider.stream([user])][-1].done
        finally:
            await provider.aclose()

    asyncio.run(check())
    first, second, plain = bodies
    assert [(item["name"], item["input_schema"]) for item in first["tools"]] == [
        (definition.name, definition.input_schema) for definition in definitions
    ]
    assert first["tools"] == second["tools"]
    assert first["thinking"] == second["thinking"] == {"type": "disabled"}
    assert plain["thinking"] == {"type": "enabled", "budget_tokens": 2048}
    assert "tools" not in plain
    assistant, grouped = second["messages"][-2:]
    assert [block["type"] for block in assistant["content"]] == [
        "text",
        "tool_use",
        "tool_use",
    ]
    assert grouped["role"] == "user"
    assert [(item["tool_use_id"], item["is_error"]) for item in grouped["content"]] == [
        ("use_read", False),
        ("use_missing", True),
    ]


def test_anthropic_raw_arguments_and_failed_stream(tmp_path, monkeypatch):
    responses = [
        _anthropic_stream(
            tools=[("use_x", "read_file", ('{"path":"x"',))], reason="tool_use"
        ),
        _anthropic_stream(
            tools=[("use_x", "read_file", ('{"path":"x"}',))], stopped=False
        ),
        ValueError("stage02-placeholder-key"),
    ]
    bodies = []
    provider = _anthropic_provider(monkeypatch, responses, bodies)
    definitions = new_default_registry(tmp_path).definitions()

    async def check():
        try:
            events = []
            for _ in responses:
                events.append(
                    [
                        event
                        async for event in provider.stream(
                            [Message("user", _QUESTION)], definitions
                        )
                    ]
                )
            assert events[0][-1].tool_calls == [
                ToolCall("use_x", "read_file", '{"path":"x"')
            ]
            assert events[1][-1].finish_reason is None or events[1][-1].err is not None
            assert events[2][-1].err is not None
            assert "stage02-placeholder-key" not in str(events[2][-1].err)
        finally:
            await provider.aclose()

    asyncio.run(check())
