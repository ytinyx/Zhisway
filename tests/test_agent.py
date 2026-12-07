import asyncio
import json
import sys

import httpx2 as httpx
import pytest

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


def _sdk_stream(provider, messages, definitions=None, environment=""):
    from zhisway.llm import Request, System
    from zhisway.prompt import build_system_prompt

    return provider.stream(
        Request(messages, definitions or [], System(build_system_prompt(), environment))
    )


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
            first = [
                event async for event in _sdk_stream(provider, [user], definitions)
            ]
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
            replay = [
                event async for event in _sdk_stream(provider, history, definitions)
            ]
            assert "".join(event.text for event in replay) == "**青禾**"
            assert [event async for event in _sdk_stream(provider, [user])][-1].done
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
                        async for event in _sdk_stream(
                            provider, [Message("user", _QUESTION)], definitions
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
            events = [
                event async for event in _sdk_stream(provider, [user], definitions)
            ]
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
            replay = [
                event async for event in _sdk_stream(provider, history, definitions)
            ]
            assert "".join(event.text for event in replay) == "**青禾**"
            assert [event async for event in _sdk_stream(provider, [user])][-1].done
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
                    async for event in _sdk_stream(
                        provider, [Message("user", _QUESTION)], definitions
                    )
                ]
                for _ in reasons
            ]
        finally:
            await provider.aclose()
        assert [events[-1].finish_reason for events in results] == reasons
        assert all(events[-1].tool_calls[0].input == "{}" for events in results[:2])
        assert results[-1][-1].err.kind == "protocol"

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
                    tools=[("call", "read_file", ('{"path":"', 'qinghe.txt"}'))],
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
                    pieces=[
                        (0, "call", "read_file", '{"path":"'),
                        (0, None, None, 'qinghe.txt"}'),
                    ],
                    reason="tool_calls",
                ),
                _openai_stream(text="青禾"),
            ]
            provider = _openai_provider(monkeypatch, replies, bodies, call_log=logger)

        async def check(provider):
            try:
                user = Message("user", _QUESTION)
                events = [
                    event async for event in _sdk_stream(provider, [user], definitions)
                ]
                history = [
                    user,
                    Message("assistant", tool_calls=events[-1].tool_calls),
                    Message("tool", tool_results=[ToolResult("call", "代号=青禾")]),
                ]
                assert [
                    event async for event in _sdk_stream(provider, history, definitions)
                ][-1].done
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
        assert first["tool_calls"] == [
            {"name": "read_file", "arguments": {"path": "qinghe.txt"}}
        ]
        assert second["tool_calls"] == []
        assert first["messages_digest"] != second["messages_digest"] == expected
        assert second["n_messages"] == len(bodies[1]["messages"])


@pytest.mark.parametrize("protocol", ["anthropic", "openai"])
def test_incomplete_tool_batch_logs_name_without_arguments(
    tmp_path, monkeypatch, protocol
):
    from zhisway.llm.call_log import ModelCallLog

    args = '{"path":"observed.txt"}'
    logger = ModelCallLog(tmp_path)
    if protocol == "anthropic":
        stream = _anthropic_stream(
            tools=[("call", "read_file", (args,))], stopped=False
        )
        provider = _anthropic_provider(monkeypatch, [stream], [], call_log=logger)
    else:
        stream = _openai_stream(pieces=[(0, "call", "read_file", args)], reason=None)
        provider = _openai_provider(monkeypatch, [stream], [], call_log=logger)

    async def check():
        try:
            events = [
                event
                async for event in _sdk_stream(provider, [Message("user", _QUESTION)])
            ]
            assert events[-1].err.kind == "protocol"
        finally:
            await provider.aclose()

    asyncio.run(check())
    logger.close()
    (path,) = (tmp_path / ".zhisway/logs").glob("*.jsonl")
    row = json.loads(path.read_text(encoding="utf-8"))
    assert row["status"] == "failed"
    assert row["tool_calls"] == [{"name": "read_file", "arguments": None}]


class _ScriptProvider:
    name = "stub"
    model = "stub"

    def __init__(self, *scripts):
        self.scripts = scripts
        self.requests = []

    async def stream(self, request):
        self.requests.append((request.messages, request.tools or None))
        for event in self.scripts[len(self.requests) - 1]:
            if isinstance(event, Exception):
                raise event
            yield event

    async def aclose(self):
        pass


async def _run_agent(agent, conv, question=_QUESTION):
    return [event async for event in agent.run(conv, question)]


@pytest.mark.parametrize("failed", [False, True])
def test_agent_measures_model_call_without_stream_delivery(
    tmp_path, monkeypatch, failed
):
    from zhisway.agent import Agent
    from zhisway.agent import agent as agent_module
    from zhisway.conversation import Conversation
    from zhisway.llm import ProviderError, StreamEvent, Usage

    now = 0
    usage = Usage(12, 5)
    monkeypatch.setattr(agent_module, "perf_counter_ns", lambda: now, raising=False)

    class TimedProvider(_ScriptProvider):
        async def stream(self, request):
            nonlocal now
            now += 7
            yield StreamEvent(text="回答")
            now += 13
            if failed:
                yield StreamEvent(err=ProviderError("request"))
                return
            now += 5
            yield StreamEvent(usage=usage)
            yield StreamEvent(done=True, finish_reason="stop")

    async def check():
        nonlocal now
        agent = Agent(TimedProvider(), new_default_registry(tmp_path))
        events = []
        async for event in agent.run(
            Conversation(), _QUESTION, include_model_timing=True
        ):
            events.append(event)
            if event.text:
                now += 100
        return events

    events = asyncio.run(check())
    (measured,) = [event for event in events if event.model_call is not None]
    assert measured.usage == (None if failed else usage)
    assert measured.model_call.first_token_ns == 7
    assert measured.model_call.elapsed_ns == (20 if failed else 25)
    assert events[-1].outcome == ("error" if failed else "success")


def test_agent_exposes_line_read_range_in_tool_event(tmp_path):
    from zhisway.agent import Agent, Phase
    from zhisway.conversation import Conversation
    from zhisway.llm import StreamEvent

    (tmp_path / "notes.txt").write_text(
        "first\nsecond\nthird\nfourth\n", encoding="utf-8"
    )
    read = _calls("page", "read_file", {"path": "notes.txt", "offset": 2, "limit": 1})
    provider = _ScriptProvider([read], [StreamEvent(text="完成", done=True)])
    agent = Agent(provider, new_default_registry(tmp_path))
    events = asyncio.run(_run_agent(agent, Conversation()))
    (tool,) = [
        event.tool for event in events if event.tool and event.tool.phase is Phase.END
    ]
    assert "offset=2" in tool.args_preview and "limit=1" in tool.args_preview
    assert tool.file_path == "notes.txt"
    assert tool.execution_ns is not None and tool.execution_ns >= 0
    assert tool.result is not None and "3\tthird" in tool.result.content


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
    provider = _ScriptProvider(
        [StreamEvent(text=_PREFACE), first],
        [StreamEvent(text="**青禾**"), StreamEvent(done=True)],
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


@pytest.mark.parametrize("protocol", ["anthropic", "openai"])
def test_agent_replays_overflow_arguments_as_tool_error(
    tmp_path, monkeypatch, protocol
):
    from zhisway.agent import Agent
    from zhisway.conversation import Conversation

    (tmp_path / "fixture.txt").write_text("fixture", encoding="utf-8")
    arguments = '{"path":"fixture.txt","value":1e309}'
    call_id = "call_overflow"
    bodies = []
    if protocol == "anthropic":
        replies = [
            _anthropic_stream(
                tools=[(call_id, "read_file", (arguments,))], reason="tool_use"
            ),
            _anthropic_stream("已收到参数错误"),
        ]
        provider = _anthropic_provider(monkeypatch, replies, bodies)
    else:
        replies = [
            _openai_stream(
                pieces=[(0, call_id, "read_file", arguments)], reason="tool_calls"
            ),
            _openai_stream(text="已收到参数错误"),
        ]
        provider = _openai_provider(monkeypatch, replies, bodies)

    conv = Conversation()

    async def check():
        try:
            return await _run_agent(
                Agent(provider, new_default_registry(tmp_path)), conv
            )
        finally:
            await provider.aclose()

    assert asyncio.run(check())[-1].done
    result = conv.messages()[-2].tool_results[0]
    assert result.tool_call_id == call_id and result.is_error
    assert "JSON" in result.content
    assistant, tool = bodies[1]["messages"][-2:]
    if protocol == "anthropic":
        assert assistant["content"][0]["input"] == {}
        assert tool["content"][0]["tool_use_id"] == call_id
    else:
        assert assistant["tool_calls"][0]["function"]["arguments"] == "{}"
        assert tool["tool_call_id"] == call_id


@pytest.mark.parametrize("protocol", ["anthropic", "openai"])
@pytest.mark.parametrize("shape", ["deeply-nested", "unpaired-surrogate"])
def test_agent_keeps_unrepresentable_arguments_at_the_tool_boundary(
    tmp_path, protocol, shape
):
    from zhisway.agent import Agent
    from zhisway.conversation import Conversation
    from zhisway.llm import Request, StreamEvent
    from zhisway.llm.anthropic_provider import _request_messages
    from zhisway.llm.openai_provider import _to_openai_messages

    if shape == "deeply-nested":
        depth = sys.getrecursionlimit() + 10
        extra = "[" * depth + "0" + "]" * depth
    else:
        extra = r'"\ud800"'
    (tmp_path / "fixture.txt").write_text("fixture", encoding="utf-8")
    target = tmp_path / "must-not-be-written.txt"
    bad_call = ToolCall(
        "bad-call",
        "write_file",
        '{"path":"must-not-be-written.txt","content":"unused","extra":' + extra + "}",
    )
    valid_call = ToolCall("valid-call", "read_file", '{"path":"fixture.txt"}')
    provider = _ScriptProvider(
        [
            StreamEvent(
                done=True,
                tool_calls=[bad_call, valid_call],
                finish_reason="tool_use" if protocol == "anthropic" else "tool_calls",
            )
        ],
        [StreamEvent(text="已收到两项结果", done=True)],
    )
    conv = Conversation()
    events = asyncio.run(
        _run_agent(Agent(provider, new_default_registry(tmp_path)), conv)
    )
    assert events[-1].done and not target.exists()
    history = provider.requests[1][0]
    assert history[-2].tool_calls[0].input == "{}"
    assert [item.tool_call_id for item in history[-1].tool_results] == [
        "bad-call",
        "valid-call",
    ]
    assert history[-1].tool_results[0].is_error
    assert not history[-1].tool_results[1].is_error
    wire = (
        _request_messages(Request(history))
        if protocol == "anthropic"
        else _to_openai_messages(Request(history))
    )
    assert httpx.Request(
        "POST", "https://fixture.test", json={"messages": wire}
    ).content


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
    assert conv.messages()[: len(previous)] == previous
    assert conv.messages()[-1].content == "模型未返回正文"
    previous = conv.messages()
    failure = asyncio.run(_run_agent(agent, conv))
    assert isinstance(failure[-1].err, ProviderError)
    assert "stage02-placeholder-key" not in str(failure[-1].err)
    assert conv.messages()[: len(previous)] == previous
    assert conv.messages()[-2].tool_results[0].tool_call_id == "write"
    assert conv.messages()[-1].content == "（请求出错，本轮已中断。）"
    assert (tmp_path / "kept.txt").exists()
    previous = conv.messages()
    assert asyncio.run(_run_agent(agent, conv))[-1].err is not None
    assert conv.messages() == previous
    assert asyncio.run(_run_agent(agent, conv))[-1].done
    assert len(conv.messages()) == len(previous) + 2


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


def _render(block, width=44):
    from rich.console import Console

    console = Console(width=width, color_system=None)
    with console.capture() as capture:
        console.print(block)
    return capture.get()


def test_tui_tool_summary_and_error_status():
    from zhisway.tool import Result
    from zhisway.tui.view import tool_result_summary

    for content in ["青禾 " * 100, "\n".join("内容" for _ in range(10))]:
        lines = _render(tool_result_summary(Result(content), 40)).splitlines()
        assert len(lines) == 8 and lines[-1].rstrip().endswith("[truncated]")
    assert "退出码 7" in _render(
        tool_result_summary(Result("详细输出", exit_code=7), 40)
    )
    assert "执行失败" in _render(
        tool_result_summary(Result("读取失败", is_error=True), 40)
    )


def test_tui_tool_blocks_show_in_order(tmp_path, monkeypatch):
    from zhisway.llm import StreamEvent
    from zhisway.tui import select
    from zhisway.tui.app import ZhiswayApp

    (tmp_path / "qinghe.txt").write_text("青禾", encoding="utf-8")
    provider = _ScriptProvider(
        [
            StreamEvent(text=_PREFACE),
            StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[ToolCall("read", "read_file", '{"path":"qinghe.txt"}')],
            ),
        ],
        [StreamEvent(text="**完成**"), StreamEvent(done=True)],
    )
    monkeypatch.setattr(select, "new_provider", lambda _config: provider)
    monkeypatch.chdir(tmp_path)
    config = ProviderConfig("Chat", "openai", "stage02-placeholder-key", "stub")
    app = ZhiswayApp([config], new_default_registry(tmp_path))
    blocks = []
    append = app._append_log

    def capture(block):
        blocks.append(_render(block))
        append(block)

    monkeypatch.setattr(app, "_append_log", capture)

    async def check():
        async with app.run_test(size=(44, 24)) as pilot:
            await pilot.press("q", "enter")
            if app._stream_task is not None:
                await asyncio.wait_for(app._stream_task, 3)
            await pilot.pause()
            assert app.query_one("#input").visible

    asyncio.run(check())
    assert len(blocks) == 5
    assert all(
        text in block
        for text, block in zip(
            ("q", _PREFACE, "read_file(qinghe.txt)", "青禾", "完成"),
            blocks,
            strict=True,
        )
    )
    assert provider.requests[1][0][-1].tool_results[0].content.endswith("青禾")


def test_tui_ctrl_c_cleans_pending_tool(tmp_path, monkeypatch):
    from zhisway.llm import StreamEvent
    from zhisway.tool import Registry, Result
    from zhisway.tui import select
    from zhisway.tui.app import ZhiswayApp

    entered = asyncio.Event()
    cleaned = asyncio.Event()
    closed = asyncio.Event()

    class SlowTool:
        category = "read"

        def name(self):
            return "slow"

        def description(self):
            return "测试慢工具"

        def parameters(self):
            return {"type": "object"}

        async def execute(self, _args):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()
            return Result("unused")

    class ClosableProvider(_ScriptProvider):
        async def aclose(self):
            closed.set()

    provider = ClosableProvider(
        [
            StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[ToolCall("slow", "slow", "{}")],
            )
        ]
    )
    registry = Registry()
    registry.register(SlowTool())
    monkeypatch.setattr(select, "new_provider", lambda _config: provider)
    app = ZhiswayApp(
        [ProviderConfig("Chat", "openai", "placeholder", "stub")], registry
    )

    async def check():
        async with app.run_test(size=(44, 24)) as pilot:
            await app.submit("慢动作")
            await asyncio.wait_for(entered.wait(), 2)
            assert app._cur_tools
            task = app._stream_task
            await pilot.press("ctrl+c")
            await asyncio.wait_for(task, 2)
            assert task.done() and cleaned.is_set() and not closed.is_set()
            assert app._timer is None and not app._cur_tools
            assert not app.query_one("#streaming-area").display
            await pilot.press("ctrl+c")
            assert closed.is_set()

    asyncio.run(check())


def test_cli_injects_default_tools(tmp_path, monkeypatch):
    from zhisway import cli
    from zhisway.config import Config

    config = ProviderConfig("Chat", "openai", "stage02-placeholder-key", "stub")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "load", lambda path: Config([config]))

    class AppStub:
        def __init__(self, providers, registry, **kwargs):
            assert providers == [config]
            assert [item.name for item in registry.definitions()] == [
                "read_file",
                "write_file",
                "edit_file",
                "bash",
                "glob",
                "grep",
                "load_skill",
                "install_skill",
            ]

        def run(self):
            pass

    monkeypatch.setattr(cli, "ZhiswayApp", AppStub)
    cli.main()


def test_tui_tool_flow_with_sdk(tmp_path, monkeypatch):
    from zhisway.tui import select
    from zhisway.tui.app import ZhiswayApp

    (tmp_path / "qinghe.txt").write_text("代号=青禾", encoding="utf-8")
    for protocol in ("anthropic", "openai"):
        bodies = []

        def explain(body, dialect=protocol):
            result = body["messages"][-1]
            if dialect == "anthropic":
                assert result["role"] == "user"
                assert result["content"][0]["tool_use_id"] == "read"
                assert "代号=青禾" in result["content"][0]["content"]
                return _anthropic_stream("**青禾**")
            assert result["role"] == "tool" and result["tool_call_id"] == "read"
            assert "代号=青禾" in result["content"]
            return _openai_stream(text="**青禾**")

        if protocol == "anthropic":
            first = _anthropic_stream(
                _PREFACE,
                [("read", "read_file", ('{"path":"qinghe.txt"}',))],
                reason="tool_use",
            )
            provider = _anthropic_provider(monkeypatch, [first, explain], bodies)
        else:
            first = _openai_stream(
                text=_PREFACE,
                pieces=[(0, "read", "read_file", '{"path":"qinghe.txt"}')],
                reason="tool_calls",
            )
            provider = _openai_provider(monkeypatch, [first, explain], bodies)

        monkeypatch.setattr(
            select, "new_provider", lambda _config, provider=provider: provider
        )
        app = ZhiswayApp(
            [ProviderConfig("stub", protocol, "placeholder", "stub")],
            new_default_registry(tmp_path),
        )

        async def check(app):
            async with app.run_test(size=(44, 24)) as pilot:
                await app.submit(_QUESTION)
                await asyncio.wait_for(app._stream_task, 4)
                assert app.conv.messages()[-1] == Message("assistant", "**青禾**")
                await pilot.press("ctrl+c")

        asyncio.run(check(app))
        assert len(bodies) == 2


def test_sdk_eof_during_continuation_never_commits_partial_text(tmp_path, monkeypatch):
    from zhisway.agent import Agent
    from zhisway.conversation import Conversation

    (tmp_path / "qinghe.txt").write_text("青禾", encoding="utf-8")
    for protocol in ("anthropic", "openai"):
        for partial in ("", "unfinished"):
            bodies = []
            if protocol == "anthropic":
                first = _anthropic_stream(
                    tools=[("read", "read_file", ('{"path":"qinghe.txt"}',))],
                    reason="tool_use",
                )
                provider = _anthropic_provider(
                    monkeypatch,
                    [
                        first,
                        _anthropic_stream(partial, stopped=False),
                    ],
                    bodies,
                )
            else:
                first = _openai_stream(
                    pieces=[(0, "read", "read_file", '{"path":"qinghe.txt"}')],
                    reason="tool_calls",
                )
                no_end = _openai_stream(text=partial, reason=None).removesuffix(
                    b"data: [DONE]\n\n"
                )
                provider = _openai_provider(monkeypatch, [first, no_end], bodies)

            async def check(active_provider):
                conv = Conversation()
                conv.add_user("既有")
                conv.add_assistant("保留")
                previous = conv.messages()
                try:
                    events = await _run_agent(
                        Agent(active_provider, new_default_registry(tmp_path)), conv
                    )
                    assert events[-1].err is not None
                    assert conv.messages()[: len(previous)] == previous
                    assert conv.messages()[-2].tool_results[0].tool_call_id == "read"
                    assert conv.messages()[-1].content == "（请求出错，本轮已中断。）"
                finally:
                    await active_provider.aclose()

            asyncio.run(check(provider))


def test_anthropic_invalid_identity_gets_protocol_error(tmp_path, monkeypatch):
    from zhisway.agent import Agent
    from zhisway.conversation import Conversation
    from zhisway.llm.call_log import ModelCallLog

    bodies = []
    bad = _anthropic_stream(
        tools=[("bad", "write_file", ('{"path":"unexpected.txt","content":"青禾"}',))],
        reason="tool_use",
    )
    logger = ModelCallLog(tmp_path, secrets=("stage02-placeholder-key",))
    provider = _anthropic_provider(
        monkeypatch,
        [
            bad.replace(b'"id": "bad"', b'"id": null'),
            bad.replace(b'"name": "write_file"', b'"name": 123'),
        ],
        bodies,
        call_log=logger,
    )

    async def check():
        agent = Agent(provider, new_default_registry(tmp_path))
        conv = Conversation()
        try:
            for _ in range(2):
                events = await _run_agent(agent, conv)
                assert events[-1].err.kind == "protocol" and conv.messages() == []
                assert not any(event.tool for event in events)
        finally:
            await provider.aclose()
            logger.close()

    asyncio.run(check())
    assert not (tmp_path / "unexpected.txt").exists()


def test_other_dialect_finish_reason_cannot_authorize_tools(tmp_path, monkeypatch):
    from zhisway.agent import Agent
    from zhisway.conversation import Conversation

    path = '{"path":"not-created.txt","content":"unexpected"}'
    responses = [
        (
            _anthropic_provider,
            _anthropic_stream(tools=[("write", "write_file", (path,))], reason="stop"),
        ),
        (
            _openai_provider,
            _openai_stream(
                pieces=[(0, "write", "write_file", path)], reason="tool_use"
            ),
        ),
    ]
    for factory, response in responses:
        bodies = []
        provider = factory(monkeypatch, [response], bodies)

        async def check(provider):
            conv = Conversation()
            try:
                events = await _run_agent(
                    Agent(provider, new_default_registry(tmp_path)), conv
                )
                assert events[-1].err.kind == "protocol"
                assert not any(event.tool for event in events)
                assert conv.messages() == []
            finally:
                await provider.aclose()

        asyncio.run(check(provider))
        assert len(bodies) == 1
        assert not (tmp_path / "not-created.txt").exists()


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
def test_sdk_diagnostics_classify_malformed_tool_batches(tmp_path, monkeypatch, protocol):
    from zhisway.llm.call_log import ModelCallLog, observe_model_calls

    if protocol == "openai":
        factory = _openai_provider
        tool_end, length_end = "tool_calls", "length"

        def reply(reason, ids=(), *, text=""):
            return _openai_stream(
                text=text,
                pieces=[
                    (index, call_id, "read_file", "{}")
                    for index, call_id in enumerate(ids)
                ],
                reason=reason,
            )
    else:
        factory = _anthropic_provider
        tool_end, length_end = "tool_use", "max_tokens"

        def reply(reason, ids=(), *, text=""):
            return _anthropic_stream(
                text,
                tools=[(call_id, "read_file", ("{}",)) for call_id in ids],
                reason=reason,
            )

    logger = ModelCallLog(tmp_path)
    provider = factory(
        monkeypatch,
        [
            reply(tool_end),
            reply(tool_end, ["duplicate", "duplicate"]),
            reply(tool_end, [" "]),
            reply(length_end, ["partial"]),
            reply(length_end, text="partial answer"),
            reply(tool_end, ["valid"]),
        ],
        [],
        call_log=logger,
    )
    outcomes = []

    def observe(model, purpose, continuation):
        def finish(status, duration, error, stage):
            outcomes.append((status, error, stage))

        return finish

    async def check():
        try:
            with observe_model_calls(observe, log=logger):
                reasons = (tool_end, tool_end, tool_end, length_end, length_end, tool_end)
                for reason in reasons:
                    events = [
                        event
                        async for event in _sdk_stream(
                            provider, [Message("user", _QUESTION)]
                        )
                    ]
                    assert events[-1].done and events[-1].err is None
                    assert events[-1].finish_reason == reason
        finally:
            await provider.aclose()
            logger.close()

    asyncio.run(check())
    assert outcomes == [
        ("failed", "protocol", "response_validation"),
        ("failed", "protocol", "response_validation"),
        ("failed", "protocol", "response_validation"),
        ("failed", "protocol", "response_validation"),
        ("success", None, None),
        ("success", None, None),
    ]


def test_tui_richlog_limits_physical_tool_rows(tmp_path, monkeypatch):
    from textual.widgets import RichLog

    from zhisway.llm import StreamEvent
    from zhisway.tui import select
    from zhisway.tui.app import ZhiswayApp

    (tmp_path / "wide.txt").write_text("abcdefgh" * 120, encoding="utf-8")
    stream = _ScriptProvider(
        [
            StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[ToolCall("wide", "read_file", '{"path":"wide.txt"}')],
            )
        ],
        [StreamEvent(text="完成"), StreamEvent(done=True)],
    )
    monkeypatch.setattr(select, "new_provider", lambda _config: stream)
    app = ZhiswayApp(
        [ProviderConfig("stub", "openai", "placeholder", "stub")],
        new_default_registry(tmp_path),
    )

    async def check():
        async with app.run_test(size=(44, 24)) as pilot:
            await pilot.press("q", "enter")
            if app._stream_task is not None:
                await asyncio.wait_for(app._stream_task, 3)
            await pilot.pause()
            rows = [part.text for part in app.query_one("#log", RichLog).lines]
            tool = next(index for index, row in enumerate(rows) if "read_file(" in row)
            end = next(index for index, row in enumerate(rows) if "[truncated]" in row)
            assert 1 <= end - tool <= 8

    asyncio.run(check())


def test_provider_reports_usage_and_environment(tmp_path, monkeypatch):
    from zhisway.llm import Usage

    definitions = new_default_registry(tmp_path).definitions()
    for factory, stream in [
        (_anthropic_provider, _anthropic_stream("回答")),
        (_openai_provider, _openai_stream(text="回答")),
    ]:
        requests = []
        provider = factory(monkeypatch, [stream], requests)

        async def receive(active):
            try:
                return [
                    event
                    async for event in _sdk_stream(
                        active,
                        [Message("user", _QUESTION)],
                        definitions,
                        "限定为只读模式",
                    )
                ]
            finally:
                await active.aclose()

        events = asyncio.run(receive(provider))
        assert [event.usage for event in events if event.usage is not None] == [
            Usage(12, 5)
        ]
        assert events[-1].done
        body = requests[0]
        if factory is _anthropic_provider:
            assert body["system"][-1]["text"] == "限定为只读模式"
        else:
            assert body["messages"][0]["content"].endswith("\n\n限定为只读模式")
            assert body["stream_options"] == {"include_usage": True}


def test_loop_reads_then_writes_across_batches(tmp_path):
    from zhisway.agent import Agent
    from zhisway.conversation import Conversation
    from zhisway.llm import StreamEvent, Usage

    path = tmp_path / "qinghe.txt"
    path.write_text("代号=青禾", encoding="utf-8")
    provider = _ScriptProvider(
        [
            StreamEvent(usage=Usage(12, 3)),
            _calls("first", "read_file", {"path": "qinghe.txt"}),
        ],
        [_calls("next", "write_file", {"path": "summary.txt", "content": "青禾"})],
        [StreamEvent(text="已写好"), StreamEvent(done=True)],
    )
    conv = Conversation()
    events = asyncio.run(
        _run_agent(Agent(provider, new_default_registry(tmp_path)), conv)
    )
    assert [event.iter for event in events if event.iter] == [1, 2, 3]
    assert [event.usage for event in events if event.usage] == [Usage(12, 3)]
    assert provider.requests[1][0][-1].tool_results[0].content.endswith("代号=青禾")
    assert provider.requests[2][0][-1].tool_results[0].tool_call_id == "next"
    assert (tmp_path / "summary.txt").read_text(encoding="utf-8") == "青禾"
    assert conv.last_role() == "assistant" and events[-1].done


def _calls(call_id, name, arguments=None):
    from zhisway.llm import StreamEvent

    return StreamEvent(
        tool_calls=[ToolCall(call_id, name, json.dumps(arguments or {}))],
        done=True,
        finish_reason="tool_calls",
    )


def test_loop_stops_on_limits_and_counts_only_consecutive_unknown(tmp_path):
    from zhisway.agent import (
        MAX_ITERATIONS,
        NOTICE_MAX_ITER,
        NOTICE_UNKNOWN_TOOLS,
        Agent,
    )
    from zhisway.conversation import Conversation

    registry = new_default_registry(tmp_path)
    for replies, reason, count in [
        (
            [
                [_calls(str(index), "read_file", {"path": "missing.txt"})]
                for index in range(MAX_ITERATIONS)
            ],
            NOTICE_MAX_ITER,
            25,
        ),
        (
            [[_calls(str(index), "unknown")] for index in range(3)],
            NOTICE_UNKNOWN_TOOLS,
            3,
        ),
        (
            [
                [_calls(str(index), name, {"path": "missing.txt"})]
                for index, name in enumerate(
                    ("unknown", "unknown", "read_file", "unknown", "unknown", "unknown")
                )
            ],
            NOTICE_UNKNOWN_TOOLS,
            6,
        ),
    ]:
        provider = _ScriptProvider(*replies)
        conv = Conversation()
        events = asyncio.run(_run_agent(Agent(provider, registry), conv))
        assert len(provider.requests) == count
        assert events[-1].notice == reason and events[-1].done
        assert conv.messages()[-1].content == reason


def test_loop_concurrent_reads_preserve_order_and_cancel_placeholders(tmp_path):
    from zhisway.agent import NOTICE_CANCELLED, Agent, Phase
    from zhisway.conversation import Conversation
    from zhisway.llm import StreamEvent
    from zhisway.tool import Registry, Result

    class Instrument:
        def __init__(self, name, category, operation):
            self.key = name
            self.category = category
            self.operation = operation

        def name(self):
            return self.key

        def description(self):
            return self.key

        def parameters(self):
            return {"type": "object"}

        async def execute(self, args):
            return await self.operation(json.loads(args))

    async def run():
        first_started = asyncio.Event()
        second_started = asyncio.Event()
        released = asyncio.Event()
        ready_to_cancel = asyncio.Event()
        stopped = asyncio.Event()
        outcomes = []
        cancellation = asyncio.Event()

        async def read(data):
            if data["order"] == 1:
                first_started.set()
                await second_started.wait()
                released.set()
                return Result("first")
            second_started.set()
            await first_started.wait()
            await released.wait()
            ready_to_cancel.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        async def write(data):
            outcomes.append(data)
            return Result("write")

        registry = Registry()
        registry.register(Instrument("read", "read", read))
        registry.register(Instrument("write", "write", write))
        first = StreamEvent(
            done=True,
            finish_reason="tool_calls",
            tool_calls=[
                ToolCall("1", "read", '{"order":1}'),
                ToolCall("2", "read", '{"order":2}'),
                ToolCall("3", "write", "{}"),
            ],
        )
        provider = _ScriptProvider([first])
        conv = Conversation()
        agent = Agent(provider, registry)

        async def request():
            return [
                event async for event in agent.run(conv, "青禾", cancel=cancellation)
            ]

        task = asyncio.create_task(request())
        await asyncio.wait_for(ready_to_cancel.wait(), 2)
        cancellation.set()
        events = await asyncio.wait_for(task, 2)
        assert stopped.is_set() and outcomes == []
        assert events[-1].notice == NOTICE_CANCELLED
        assert [e.tool.phase for e in events if e.tool] == [
            Phase.START,
            Phase.START,
            Phase.END,
            Phase.END,
        ]
        results = conv.messages()[-2].tool_results
        assert [item.tool_call_id for item in results] == ["1", "2", "3"]
        assert results[0].content == "first" and all(
            item.is_error for item in results[1:]
        )
        assert conv.messages()[-1].content == NOTICE_CANCELLED

    asyncio.run(run())


def test_loop_plan_blocks_undeclared_effects(tmp_path):
    from zhisway.agent import Agent, Mode
    from zhisway.conversation import Conversation
    from zhisway.llm import StreamEvent
    from zhisway.prompt.reminder import plan_reminder

    class PlanProvider(_ScriptProvider):
        async def stream(self, request):
            assert request.reminder == plan_reminder(not self.requests)
            async for event in super().stream(request):
                yield event

    provider = PlanProvider(
        [_calls("write", "write_file", {"path": "blocked.txt", "content": "青禾"})],
        [StreamEvent(text="计划"), StreamEvent(done=True)],
    )
    conv = Conversation()

    async def check():
        agent = Agent(provider, new_default_registry(tmp_path))
        return [event async for event in agent.run(conv, _QUESTION, mode=Mode.PLAN)]

    assert asyncio.run(check())[-1].done
    assert [tool.name for tool in provider.requests[0][1]] == [
        "read_file",
        "glob",
        "grep",
    ]
    assert provider.requests[1][0][-1].tool_results[0].is_error
    assert not (tmp_path / "blocked.txt").exists()


def test_loop_tui_plan_do_and_usage(tmp_path, monkeypatch):
    from zhisway.agent import Mode
    from zhisway.llm import StreamEvent, Usage
    from zhisway.prompt.reminder import EXECUTE_DIRECTIVE, plan_reminder
    from zhisway.tui import select
    from zhisway.tui.app import ZhiswayApp

    class PlanProvider(_ScriptProvider):
        def __init__(self, *scripts):
            super().__init__(*scripts)
            self.suffixes = []

        async def stream(self, request):
            self.suffixes.append(request.reminder)
            async for event in super().stream(request):
                yield event

    provider = PlanProvider(
        [
            StreamEvent(text="先调查"),
            StreamEvent(usage=Usage(12, 5)),
            StreamEvent(done=True),
        ],
        [_calls("write", "write_file", {"path": "summary.txt", "content": "青禾"})],
        [
            StreamEvent(text="写好"),
            StreamEvent(usage=Usage(13, 2)),
            StreamEvent(done=True),
        ],
    )
    monkeypatch.setattr(select, "new_provider", lambda _conf: provider)
    app = ZhiswayApp(
        [ProviderConfig("stub", "openai", "placeholder", "stub")],
        new_default_registry(tmp_path),
    )

    async def check():
        async with app.run_test(size=(60, 24)) as pilot:
            await app.submit("/plan")
            assert app.mode is Mode.PLAN and provider.requests == []
            await app.submit("做计划")
            await asyncio.wait_for(app._stream_task, 3)
            assert app._usage == Usage(12, 5)
            assert provider.suffixes == [plan_reminder(True)]
            assert not (tmp_path / "summary.txt").exists()
            await app.submit("/do")
            await asyncio.wait_for(app._stream_task, 3)
            assert app.mode is Mode.NORMAL
            assert provider.requests[1][0][-1].content == EXECUTE_DIRECTIVE
            assert (tmp_path / "summary.txt").read_text(encoding="utf-8") == "青禾"
            assert app._usage == Usage(25, 7)
            assert app._iteration == 0 and not app._cur_tools

            await pilot.press("ctrl+c")

    asyncio.run(check())


def test_loop_cancel_joins_read_workers_before_reading_results(tmp_path):
    from zhisway.agent import NOTICE_CANCELLED, Agent
    from zhisway.conversation import Conversation
    from zhisway.llm import StreamEvent
    from zhisway.tool import Registry

    async def check():
        running = asyncio.Event()
        cancel = asyncio.Event()
        exited = set()

        class Measure:
            category = "read"
            started = 0

            def name(self):
                return "measure"

            def description(self):
                return "test"

            def parameters(self):
                return {"type": "object"}

            async def execute(self, args):
                slow_cleanup = json.loads(args)["slow_cleanup"]
                self.started += 1
                if self.started == 2:
                    running.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    if slow_cleanup:
                        await asyncio.sleep(0.05)
                    exited.add(slow_cleanup)

        registry = Registry()
        registry.register(Measure())
        provider = _ScriptProvider(
            [
                StreamEvent(
                    done=True,
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall("a", "measure", '{"slow_cleanup":false}'),
                        ToolCall("b", "measure", '{"slow_cleanup":true}'),
                    ],
                )
            ]
        )
        agent, conv = Agent(provider, registry), Conversation()

        async def consume():
            return [event async for event in agent.run(conv, _QUESTION, cancel=cancel)]

        turn = asyncio.create_task(consume())
        await asyncio.wait_for(running.wait(), 2)
        cancel.set()
        events = await asyncio.wait_for(turn, 2)
        assert events[-1].notice == NOTICE_CANCELLED
        assert exited == {True, False}
        assert [result.tool_call_id for result in conv.messages()[-2].tool_results] == [
            "a",
            "b",
        ]

    asyncio.run(check())


def test_loop_cancel_prevents_dispatch_at_iteration_or_tool_start(tmp_path):
    from zhisway.agent import NOTICE_CANCELLED, Agent, Phase
    from zhisway.conversation import Conversation

    async def check():
        for before_tool in (False, True):
            cancel = asyncio.Event()
            registry = new_default_registry(tmp_path)
            provider = _ScriptProvider(
                [_calls("id", "write_file", {"path": "late.txt", "content": "青禾"})]
            )
            conversation = Conversation()
            iterator = Agent(provider, registry).run(
                conversation, _QUESTION, cancel=cancel
            )
            assert (await anext(iterator)).iter == 1
            if before_tool:
                assert (await anext(iterator)).tool.phase is Phase.START
            cancel.set()
            remaining = [event async for event in iterator]
            assert remaining[-1].notice == NOTICE_CANCELLED
            assert len(provider.requests) == int(before_tool)
            assert not (tmp_path / "late.txt").exists()

    asyncio.run(check())


def test_loop_cancel_completes_started_tool_without_dispatching_it(tmp_path):
    from zhisway.agent import NOTICE_CANCELLED, Agent, Phase
    from zhisway.conversation import Conversation

    async def check():
        cancel = asyncio.Event()
        conv = Conversation()
        provider = _ScriptProvider(
            [_calls("write", "write_file", {"path": "late.txt", "content": "青禾"})]
        )
        agent = Agent(provider, new_default_registry(tmp_path))
        events = agent.run(conv, _QUESTION, cancel=cancel)
        assert (await anext(events)).iter == 1
        started = (await anext(events)).tool
        assert started is not None and started.phase is Phase.START
        cancel.set()
        remaining = [event async for event in events]

        assert not (tmp_path / "late.txt").exists()
        receipt = ToolResult("write", NOTICE_CANCELLED, is_error=True)
        assert conv.messages()[-2].tool_results == [receipt]
        assert conv.messages()[-1] == Message("assistant", NOTICE_CANCELLED)
        ended = [event.tool for event in remaining if event.tool is not None]
        assert [(tool.phase, tool.name, tool.args_preview) for tool in ended] == [
            (Phase.END, started.name, started.args_preview)
        ]
        assert ended[0].result is not None
        assert ended[0].result.content == receipt.content and ended[0].result.is_error

    asyncio.run(check())


@pytest.mark.parametrize(
    ("protocol", "key"), [("anthropic", "escape"), ("openai", "ctrl+c")]
)
def test_loop_tui_cancel_in_approval_completes_batch_and_replays_both_sdk_formats(
    tmp_path, monkeypatch, protocol, key
):
    from textual.widgets import RichLog

    from zhisway.agent import NOTICE_CANCELLED
    from zhisway.compact.state import SessionContext
    from zhisway.permission.engine import new_engine
    from zhisway.tui import select
    from zhisway.tui.app import SessionState, ZhiswayApp

    (tmp_path / "qinghe.txt").write_text("青禾", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    calls = (
        ("read", "read_file", '{"path":"qinghe.txt"}'),
        ("write", "write_file", '{"path":"late.txt","content":"青禾"}'),
        ("later", "read_file", '{"path":"skipped.txt"}'),
    )
    bodies = []
    if protocol == "anthropic":
        first, second = [
            _anthropic_stream(
                tools=[(call_id, name, (args,)) for call_id, name, args in batch],
                reason="tool_use",
            )
            for batch in (calls[:1], calls[1:])
        ]
        provider = _anthropic_provider(
            monkeypatch, [first, second, _anthropic_stream("继续完成")], bodies
        )
    else:
        first, second = [
            _openai_stream(
                pieces=[(i, *call) for i, call in enumerate(batch)], reason="tool_calls"
            )
            for batch in (calls[:1], calls[1:])
        ]
        provider = _openai_provider(
            monkeypatch, [first, second, _openai_stream(text="继续完成")], bodies
        )

    monkeypatch.setattr(select, "new_provider", lambda _config: provider)
    app = ZhiswayApp(
        [ProviderConfig("stub", protocol, "placeholder", "stub")],
        new_default_registry(tmp_path),
        permission_engine=new_engine(tmp_path, user_home=tmp_path / "home"),
        session=SessionContext.create(tmp_path),
    )

    async def check():
        requesting_approval = asyncio.Event()
        show_approval = app._show_approval

        def signal_approval(request):
            show_approval(request)
            requesting_approval.set()

        monkeypatch.setattr(app, "_show_approval", signal_approval)
        async with app.run_test(size=(64, 30)) as pilot:
            await app.submit(_QUESTION)
            task = app._stream_task
            await asyncio.wait_for(requesting_approval.wait(), 3)
            approval = app._approval
            assert approval is not None and approval.name == "write_file"
            assert app._iteration == 2
            await pilot.press(key)
            await asyncio.wait_for(task, 3)
            assert approval.respond.cancelled() and app._approval is None
            assert app.state is SessionState.IDLE and not app._cur_tools
            assert app.conv.messages()[-2].tool_results == [
                ToolResult("write", NOTICE_CANCELLED, is_error=True),
                ToolResult("later", NOTICE_CANCELLED, is_error=True),
            ]
            assert app.conv.messages()[-1] == Message("assistant", NOTICE_CANCELLED)
            assert not (tmp_path / "late.txt").exists()
            assert len(bodies) == 2

            await app.submit("继续")
            await asyncio.wait_for(app._stream_task, 3)
            assert app.conv.messages()[-1] == Message("assistant", "继续完成")
            assert app._usage.input_tokens == 36 and app._usage.output_tokens == 15
            await pilot.pause()
            rows = [part.text for part in app.query_one("#log", RichLog).lines]
            start = next(index for index, row in enumerate(rows) if "read_file(" in row)
            end = next(
                (index for index, row in enumerate(rows) if "write_file(" in row), None
            )
            assert end is not None and start < end
            assert NOTICE_CANCELLED in rows[end + 2]
            assert not any("skipped.txt" in row for row in rows)
            await pilot.press("ctrl+c")

    asyncio.run(check())
    assert len(bodies) == 3
    replay = bodies[2]["messages"]
    if protocol == "anthropic":
        results = [
            block
            for message in replay
            if message["role"] == "user" and isinstance(message["content"], list)
            for block in message["content"]
            if block["type"] == "tool_result"
        ]
        assert [item["tool_use_id"] for item in results] == ["read", "write", "later"]
        assert [item["is_error"] for item in results] == [False, True, True]
    else:
        results = [message for message in replay if message["role"] == "tool"]
        assert [item["tool_call_id"] for item in results] == ["read", "write", "later"]
    assert "青禾" in results[0]["content"]
    assert [item["content"] for item in results[1:]] == [NOTICE_CANCELLED] * 2
    assert replay[-2:] == [
        {"role": "assistant", "content": NOTICE_CANCELLED},
        {"role": "user", "content": "继续"},
    ]


def test_loop_reports_confirmed_usage_before_cancellation(tmp_path):
    from zhisway.agent import NOTICE_CANCELLED, Agent
    from zhisway.conversation import Conversation
    from zhisway.llm import StreamEvent, Usage

    class Finishing:
        name = model = "test"

        async def stream(self, *_args):
            yield StreamEvent(usage=Usage(10, 2))
            await asyncio.Event().wait()

    async def check():
        cancel = asyncio.Event()
        agent = Agent(Finishing(), new_default_registry(tmp_path))
        events = agent.run(Conversation(), _QUESTION, cancel=cancel)
        assert (await anext(events)).iter == 1
        assert (await asyncio.wait_for(anext(events), 0.3)).usage == Usage(10, 2)
        cancel.set()
        assert [event async for event in events][-1].notice == NOTICE_CANCELLED

    asyncio.run(check())


def test_cancelled_openai_tail_usage_is_logged_before_statusbar_update(
    tmp_path, monkeypatch
):
    from openai import AsyncOpenAI

    from zhisway.llm import Usage, openai_provider
    from zhisway.llm.call_log import ModelCallLog
    from zhisway.tui.app import SessionState, ZhiswayApp

    async def check():
        waiting_for_end = asyncio.Event()
        stream_closed = asyncio.Event()

        class PausedTail(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield _openai_stream(
                    text="青禾",
                    pieces=[(0, "call", "read_file", '{"path":"observed.txt"}')],
                    reason="tool_calls",
                ).removesuffix(b"data: [DONE]\n\n")
                waiting_for_end.set()
                await asyncio.Future()

            async def aclose(self):
                stream_closed.set()

        def handler(request):
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=PausedTail(),
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(
            openai_provider,
            "AsyncOpenAI",
            lambda **kw: AsyncOpenAI(http_client=client, **kw),
        )
        log = ModelCallLog(tmp_path)
        config = ProviderConfig("Chat", "openai", "placeholder", "stub")
        app = ZhiswayApp([config], call_log=log)
        try:
            async with app.run_test() as pilot:
                await app.submit(_QUESTION)
                await asyncio.wait_for(waiting_for_end.wait(), 3)
                task = app._stream_task
                assert task is not None
                await pilot.press("escape")
                await asyncio.wait_for(task, 3)
                assert stream_closed.is_set()
                assert app.state is SessionState.IDLE and app._usage == Usage()
        finally:
            log.close()

    asyncio.run(check())
    (path,) = (tmp_path / ".zhisway" / "logs").glob("*.jsonl")
    (line,) = path.read_text(encoding="utf-8").splitlines()
    row = json.loads(line)
    assert row["status"] == "cancelled" and row["usage_complete"] is True
    assert row["tokens"] == {"prompt_tokens": 12, "completion_tokens": 5}
    assert row["tool_calls"] == [{"name": "read_file", "arguments": None}]
