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


def _openai_stream(*, text="", pieces=(), reason="stop"):
    chunks = [
        {
            "choices": [
                {"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}
            ]
        }
    ]
    if text:
        chunks.append(
            {
                "choices": [
                    {"index": 0, "delta": {"content": text}, "finish_reason": None}
                ]
            }
        )
    for index, call_id, name, fragment in pieces:
        function = {"arguments": fragment}
        if name is not None:
            function["name"] = name
        entry = {"index": index, "function": function}
        if call_id is not None:
            entry.update({"id": call_id, "type": "function"})
        chunks.append(
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {"tool_calls": [entry]},
                        "finish_reason": None,
                    }
                ]
            }
        )
    if reason is not None:
        chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]})
    chunks.append(
        {
            "choices": [],
            "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
        }
    )
    prefix = {
        "id": "stub",
        "model": "stub",
        "object": "chat.completion.chunk",
        "created": 1,
    }
    return (
        "".join(
            f"data: {json.dumps(prefix | item, ensure_ascii=False)}\n\n"
            for item in chunks
        )
        + "data: [DONE]\n\n"
    ).encode()


def _openai_provider(
    monkeypatch, replies, bodies, *, url="https://api.deepseek.com", call_log=None
):
    from openai import AsyncOpenAI

    from zhisway.llm import openai_provider

    client = _http_replies(replies, bodies)
    monkeypatch.setattr(
        openai_provider,
        "AsyncOpenAI",
        lambda **kw: AsyncOpenAI(http_client=client, **kw),
    )
    return openai_provider.OpenAIProvider(
        ProviderConfig("Chat", "openai", "stage02-placeholder-key", "stub", url),
        call_log=call_log,
    )


def test_openai_tool_stream_and_replay(tmp_path, monkeypatch):
    bodies = []
    provider = _openai_provider(
        monkeypatch,
        [
            _openai_stream(
                text=_PREFACE,
                pieces=[
                    (1, "call_missing", "read_file", '{"path":"missing'),
                    (0, "call_read", "read_file", '{"path":"notes/'),
                    (1, None, None, '.txt"}'),
                    (0, None, None, 'qinghe.txt"}'),
                ],
                reason="tool_calls",
            ),
            _openai_stream(text="**青禾**"),
            _openai_stream(text="普通回答"),
        ],
        bodies,
    )
    definitions = new_default_registry(tmp_path).definitions()

    async def check():
        try:
            user = Message("user", _QUESTION)
            events = [event async for event in provider.stream([user], definitions)]
            assert "".join(event.text for event in events) == _PREFACE
            terminal = events[-1]
            assert terminal.done and terminal.finish_reason == "tool_calls"
            assert [call.id for call in terminal.tool_calls] == [
                "call_read",
                "call_missing",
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
                        ToolResult("call_read", "1\t代号=青禾"),
                        ToolResult("call_missing", "未找到", True),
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
    assert [
        (item["type"], item["function"]["name"], item["function"]["parameters"])
        for item in first["tools"]
    ] == [
        ("function", definition.name, definition.input_schema)
        for definition in definitions
    ]
    assert first["tools"] == second["tools"]
    assert first["thinking"] == second["thinking"] == {"type": "disabled"}
    assert "tools" not in plain and "thinking" not in plain
    assistant, good, bad = second["messages"][-3:]
    assert (
        assistant["content"] == _PREFACE
        and assistant["tool_calls"][0]["id"] == "call_read"
    )
    assert [(item["role"], item["tool_call_id"]) for item in (good, bad)] == [
        ("tool", "call_read"),
        ("tool", "call_missing"),
    ]
    assert bad["content"] == "未找到"


def test_openai_finish_reasons_and_thinking(tmp_path, monkeypatch):
    bodies = []
    reasons = ["stop", "length", None]
    responses = [
        _openai_stream(pieces=[(0, "call", "read_file", "")], reason=reason)
        for reason in reasons
    ]
    provider = _openai_provider(
        monkeypatch, responses, bodies, url="https://other.invalid/v1"
    )
    definitions = new_default_registry(tmp_path).definitions()

    async def check():
        try:
            results = [
                [
                    event
                    async for event in provider.stream(
                        [Message("user", _QUESTION)], definitions
                    )
                ]
                for _ in reasons
            ]
        finally:
            await provider.aclose()
        assert [events[-1].finish_reason for events in results] == reasons
        assert all(events[-1].tool_calls[0].input == "{}" for events in results)

    asyncio.run(check())
    assert all("thinking" not in body for body in bodies)


def test_tool_request_logs(tmp_path, monkeypatch):
    from hashlib import sha256

    from zhisway.llm.call_log import ModelCallLog

    definitions = new_default_registry(tmp_path).definitions()
    for field in ("anthropic", "openai"):
        bodies = []
        run_dir = tmp_path / field
        logger = ModelCallLog(run_dir)
        if field == "anthropic":
            replies = [
                _anthropic_stream(
                    tools=[("call", "read_file", ('{"path":"qinghe.txt"}',))],
                    reason="tool_use",
                ),
                _anthropic_stream("青禾"),
            ]
            provider = _anthropic_provider(
                monkeypatch, replies, bodies, call_log=logger
            )
        else:
            replies = [
                _openai_stream(
                    pieces=[(0, "call", "read_file", '{"path":"qinghe.txt"}')],
                    reason="tool_calls",
                ),
                _openai_stream(text="青禾"),
            ]
            provider = _openai_provider(monkeypatch, replies, bodies, call_log=logger)

        async def check(provider):
            try:
                user = Message("user", _QUESTION)
                events = [event async for event in provider.stream([user], definitions)]
                history = [
                    user,
                    Message("assistant", tool_calls=events[-1].tool_calls),
                    Message("tool", tool_results=[ToolResult("call", "代号=青禾")]),
                ]
                assert [event async for event in provider.stream(history, definitions)][
                    -1
                ].done
            finally:
                await provider.aclose()

        asyncio.run(check(provider))
        logger.close()
        (path,) = (run_dir / ".zhisway/logs").glob("*.jsonl")
        first, second = map(json.loads, path.read_text(encoding="utf-8").splitlines())
        expected = sha256(
            json.dumps(
                bodies[1]["messages"], ensure_ascii=False, sort_keys=True
            ).encode()
        ).hexdigest()[:16]
        assert first["tool_calls"] == ["read_file"] and second["tool_calls"] == []
        assert first["messages_digest"] != second["messages_digest"] == expected
        assert second["n_messages"] == len(bodies[1]["messages"])


class _ScriptProvider:
    name = "stub"
    model = "stub"

    def __init__(self, *scripts):
        self.scripts = scripts
        self.requests = []

    async def stream(self, messages, tools=None):
        self.requests.append((messages, tools))
        for event in self.scripts[len(self.requests) - 1]:
            if isinstance(event, Exception):
                raise event
            yield event

    async def aclose(self):
        pass


async def _run_agent(agent, conv, question=_QUESTION):
    return [event async for event in agent.run(conv, question)]


def test_agent_runs_one_batch_and_continues_once(tmp_path):
    from zhisway.agent import Agent, Phase
    from zhisway.conversation import Conversation
    from zhisway.llm import StreamEvent

    first = StreamEvent(
        done=True,
        finish_reason="tool_calls",
        tool_calls=[
            ToolCall(
                "write", "write_file", '{"path":"qinghe.txt","content":"代号=青禾"}'
            ),
            ToolCall("read", "read_file", '{"path":"qinghe.txt"}'),
        ],
    )
    ignored = StreamEvent(
        done=True, finish_reason="tool_calls", tool_calls=[ToolCall("", "bash", "{")]
    )
    provider = _ScriptProvider(
        [StreamEvent(text=_PREFACE), first],
        [StreamEvent(text="**青禾**"), ignored],
    )
    conv = Conversation()
    events = asyncio.run(
        _run_agent(Agent(provider, new_default_registry(tmp_path)), conv)
    )
    tool_steps = [event.tool for event in events if event.tool is not None]
    assert [event.phase for event in tool_steps] == [
        Phase.START,
        Phase.END,
        Phase.START,
        Phase.END,
    ]
    assert [event.name for event in tool_steps[::2]] == ["write_file", "read_file"]
    assert len(provider.requests) == 2 and events[-1].done
    records = provider.requests[1][0][-1].tool_results
    assert [item.tool_call_id for item in records] == ["write", "read"]
    assert records[1].content.endswith("代号=青禾")
    assert (tmp_path / "qinghe.txt").read_text(encoding="utf-8") == "代号=青禾"
    assert conv.messages()[-1] == Message("assistant", "**青禾**")


def test_agent_rejects_incomplete_batch(tmp_path):
    from zhisway.agent import Agent
    from zhisway.conversation import Conversation
    from zhisway.llm import StreamEvent

    write = ToolCall(
        "write", "write_file", '{"path":"should-not-exist.txt","content":"青禾"}'
    )
    for calls, reason in [
        ([write, ToolCall("", "read_file", "{}")], "tool_calls"),
        ([write, ToolCall("write", "read_file", "{}")], "tool_use"),
        ([write, ToolCall("read", "", "{}")], "stop"),
        ([write], "length"),
        ([write], None),
    ]:
        provider = _ScriptProvider(
            [StreamEvent(done=True, tool_calls=calls, finish_reason=reason)]
        )
        conv = Conversation()
        conv.add_user("历史")
        conv.add_assistant("保留")
        previous = conv.messages()
        events = asyncio.run(
            _run_agent(Agent(provider, new_default_registry(tmp_path)), conv)
        )
        assert events[-1].err.kind == "protocol"
        assert not any(event.tool for event in events)
        assert len(provider.requests) == 1 and conv.messages() == previous
    assert not (tmp_path / "should-not-exist.txt").exists()


def test_agent_reports_parameter_errors_by_id(tmp_path):
    from zhisway.agent import Agent
    from zhisway.conversation import Conversation
    from zhisway.llm import StreamEvent

    provider = _ScriptProvider(
        [
            StreamEvent(
                done=True,
                tool_calls=[ToolCall("bad", "read_file", "{")],
                finish_reason="stop",
            )
        ],
        [StreamEvent(done=True)],
    )
    conv = Conversation()
    events = asyncio.run(
        _run_agent(Agent(provider, new_default_registry(tmp_path)), conv)
    )
    history = provider.requests[1][0]
    assert history[-2].tool_calls == [ToolCall("bad", "read_file", "{}")]
    assert history[-1].tool_results[0].is_error
    assert history[-1].tool_results[0].tool_call_id == "bad"
    assert (
        events[-1].done
        and conv.messages()[-1].content == "本轮工具已执行，可以继续提问"
    )


def test_agent_text_stream_and_rollback(tmp_path):
    from zhisway.agent import Agent
    from zhisway.conversation import Conversation
    from zhisway.llm import ProviderError, StreamEvent

    text_only = [
        StreamEvent(text="**青禾**"),
        StreamEvent(done=True, finish_reason="length"),
    ]
    write = ToolCall("write", "write_file", '{"path":"kept.txt","content":"青禾"}')
    provider = _ScriptProvider(
        text_only,
        [StreamEvent(done=True)],
        [StreamEvent(done=True, tool_calls=[write], finish_reason="tool_calls")],
        [StreamEvent(text="未完成"), OSError("stage02-placeholder-key")],
        [StreamEvent(text="不完整")],
        text_only,
    )
    conv = Conversation()
    agent = Agent(provider, new_default_registry(tmp_path))
    assert asyncio.run(_run_agent(agent, conv))[-1].done and len(provider.requests) == 1
    previous = conv.messages()
    empty = asyncio.run(_run_agent(agent, conv))
    assert "模型未返回正文" in "".join(event.text for event in empty)
    assert conv.messages() == previous
    failure = asyncio.run(_run_agent(agent, conv))
    assert isinstance(failure[-1].err, ProviderError)
    assert "stage02-placeholder-key" not in str(failure[-1].err)
    assert conv.messages() == previous and (tmp_path / "kept.txt").exists()
    assert asyncio.run(_run_agent(agent, conv))[-1].err is not None
    assert conv.messages() == previous
    assert asyncio.run(_run_agent(agent, conv))[-1].done and len(conv.messages()) == 4


def test_agent_masks_config_secrets(tmp_path):
    from zhisway.agent import Agent
    from zhisway.conversation import Conversation
    from zhisway.llm import StreamEvent

    secret = "stage02-placeholder-key"
    (tmp_path / "qinghe.txt").write_text(secret, encoding="utf-8")
    call = StreamEvent(
        done=True,
        finish_reason="tool_calls",
        tool_calls=[
            ToolCall("read", "read_file", '{"path":"qinghe.txt"}'),
            ToolCall("shell", "bash", json.dumps({"command": f"echo {secret}"})),
        ],
    )
    provider = _ScriptProvider([call], [StreamEvent(done=True)])
    conv = Conversation()
    events = asyncio.run(
        _run_agent(
            Agent(provider, new_default_registry(tmp_path), secrets=(secret,)), conv
        )
    )
    assert events[-1].done
    assert secret not in repr(events) + repr(provider.requests[1]) + repr(
        conv.messages()
    )
    assert "[redacted]" in repr(provider.requests[1])
