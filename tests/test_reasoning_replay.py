import asyncio
import json

import pytest
from test_agent import _anthropic_stream, _http_replies, _openai_stream, _run_agent

from zhisway.agent import Agent
from zhisway.agent.runtime import SessionRuntime
from zhisway.compact.state import SessionContext
from zhisway.config import ProviderConfig
from zhisway.conversation import Conversation
from zhisway.llm import Message, Request
from zhisway.session import Record, SessionWriter, load_session
from zhisway.tool import new_default_registry


def _stream_with_reasoning(parts, **kwargs):
    stream = _openai_stream(**kwargs)
    prefix = json.loads(stream.splitlines()[0][6:])
    notices = b"".join(
        (
            "data: "
            + json.dumps(
                prefix
                | {
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"reasoning_content": fragment},
                            "finish_reason": None,
                        }
                    ]
                },
                ensure_ascii=False,
            )
            + "\n\n"
        ).encode()
        for fragment in parts
    )
    first, rest = stream.split(b"\n\n", 1)
    return first + b"\n\n" + notices + rest


@pytest.mark.parametrize(
    ("format", "url", "effort", "sent_effort"),
    [
        ("deepseek", "https://api.deepseek.com", "max", "max"),
        ("mimo", "https://api.xiaomimimo.com/v1", "on", None),
    ],
)
def test_thinking_tool_roundtrip_and_archive(
    tmp_path, monkeypatch, format, url, effort, sent_effort
):
    from openai import AsyncOpenAI

    from zhisway.llm import openai_provider

    bodies = []
    responses = [
        _stream_with_reasoning(
            ["private-", "plan"],
            pieces=[(0, "one", "read_file", '{"path":"sample.txt"}')],
            reason="tool_calls",
        ),
        _stream_with_reasoning(["private-answer-plan"], text="公开答复"),
        _openai_stream(text="继续"),
        _openai_stream(text="其他端点"),
        _openai_stream(text="关闭推理"),
    ]
    client = _http_replies(responses, bodies)
    monkeypatch.setattr(
        openai_provider,
        "AsyncOpenAI",
        lambda **kw: AsyncOpenAI(http_client=client, **kw),
    )

    def provider(base=url, level=effort):
        return openai_provider.OpenAIProvider(
            ProviderConfig(
                "Chat",
                "openai",
                "fixture-secret",
                "fixture-model",
                base,
                reasoning_effort=level,
                reasoning_format=format,
            )
        )

    async def check():
        (tmp_path / "sample.txt").write_text("file", encoding="utf-8")
        registry = new_default_registry(tmp_path)
        session = SessionContext.create(tmp_path)
        writer = SessionWriter.open(session)
        assert writer is not None
        runtime = SessionRuntime(session, 100_000, writer=writer)
        selected = provider()
        try:
            events = await _run_agent(
                Agent(selected, registry, runtime=runtime), Conversation(), "读取文件"
            )
            assert events[-1].outcome == "success"
            assert "".join(event.text for event in events) == "公开答复"
            assert bodies[0]["thinking"] == {"type": "enabled"}
            assert bodies[0].get("reasoning_effort") == sent_effort
            assert bodies[1]["messages"][-2]["reasoning_content"] == "private-plan"
            await runtime.close_writer()

            archive = load_session(session)
            history = [*archive.messages, Message("user", "继续")]
            request = Request(history, registry.definitions())
            resumed = [event async for event in provider().stream(request)]
            assert resumed[-1].done
            messages = [m for m in bodies[2]["messages"] if m["role"] == "assistant"]
            assert [m["reasoning_content"] for m in messages] == [
                "private-plan",
                "private-answer-plan",
            ]

            switched = provider("https://other.example/v1")
            other_result = [event async for event in switched.stream(request)]
            if format == "mimo":
                assert len(bodies) == 3
                assert other_result[-1].err.kind == "reasoning_history"
                with_default = provider("https://other.example/v1", None)
                default_result = [event async for event in with_default.stream(request)]
                assert default_result[-1].done
                assert bodies[3]["thinking"] == {"type": "disabled"}
            else:
                assert other_result[-1].done
                previous = [
                    m for m in bodies[3]["messages"] if m["role"] == "assistant"
                ]
                assert [m["reasoning_content"] for m in previous] == ["", ""]
            assert "private-plan" not in json.dumps(bodies[3])
            disabled = provider(level="off")
            _ = [event async for event in disabled.stream(request)]
            assert bodies[4]["thinking"] == {"type": "disabled"}
            assert "reasoning_effort" not in bodies[4]
            assert "private-plan" not in json.dumps(bodies[4])
        finally:
            await runtime.close_writer()
            await selected.aclose()

    asyncio.run(check())


def test_native_archive_discards_replay_containing_a_known_credential(tmp_path):
    from zhisway.llm.reasoning import ReasoningReplay, ThinkingBlock
    from zhisway.session.writer import archive_path

    ctx = SessionContext.create(tmp_path)
    credential = "private-synthetic-credential"
    writer = SessionWriter.open(ctx, secrets=(credential,))
    assert writer is not None

    async def check():
        try:
            await writer.append_async(
                Record("message", message=Message("user", "ask"), turn_id="turn")
            )
            replay = ReasoningReplay(
                "1" * 64,
                blocks=(ThinkingBlock(0, f"thinking used {credential}", "signature"),),
                layout=(len("reply"),),
            )
            await writer.append_async(
                Record(
                    "message",
                    message=Message("assistant", "reply", reasoning_replay=replay),
                    turn_id="turn",
                    outcome="success",
                )
            )
        finally:
            await writer.aclose()

    asyncio.run(check())
    assert credential not in archive_path(ctx).read_text(encoding="utf-8")
    loaded = load_session(ctx)
    assert loaded.messages[-1].content == "reply"
    assert loaded.messages[-1].reasoning_replay is None


def test_anthropic_adaptive_effort_and_signed_tool_replay(tmp_path, monkeypatch):
    from anthropic import AsyncAnthropic

    from zhisway.llm import anthropic_provider

    def signed_stream():
        first = _anthropic_stream(
            tools=[("read_file", "use_read", ('{"path":"sample.txt"}',))],
            reason="tool_use",
        )
        events = []
        for line in first.splitlines():
            if not line.startswith(b"data: "):
                continue
            event = json.loads(line[6:])
            if "index" in event:
                event["index"] += 1
            events.append(event)
            if event["type"] == "message_start":
                events.extend(
                    [
                        {
                            "type": "content_block_start",
                            "index": 0,
                            "content_block": {
                                "type": "thinking",
                                "thinking": "",
                                "signature": "",
                            },
                        },
                        {
                            "type": "content_block_delta",
                            "index": 0,
                            "delta": {
                                "type": "thinking_delta",
                                "thinking": "private context",
                            },
                        },
                        {
                            "type": "content_block_delta",
                            "index": 0,
                            "delta": {
                                "type": "signature_delta",
                                "signature": "signed-context",
                            },
                        },
                        {"type": "content_block_stop", "index": 0},
                    ]
                )
        return "".join(
            f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
        ).encode()

    bodies = []
    client = _http_replies([signed_stream(), _anthropic_stream("公开答复")], bodies)
    monkeypatch.setattr(
        anthropic_provider,
        "AsyncAnthropic",
        lambda **kw: AsyncAnthropic(http_client=client, **kw),
    )
    provider = anthropic_provider.AnthropicProvider(
        ProviderConfig(
            "Messages",
            "anthropic",
            "fixture-secret",
            "fixture-model",
            reasoning_effort="high",
            reasoning_format="anthropic",
        )
    )

    async def check():
        (tmp_path / "sample.txt").write_text("file", encoding="utf-8")
        registry = new_default_registry(tmp_path)
        try:
            events = await _run_agent(Agent(provider, registry), Conversation())
            assert events[-1].outcome == "success"
            assert "".join(event.text for event in events) == "公开答复"
            assert bodies[0]["thinking"] == {"type": "adaptive"}
            assert bodies[0]["output_config"] == {"effort": "high"}
            assert bodies[1]["messages"][-2]["content"][0] == {
                "type": "thinking",
                "thinking": "private context",
                "signature": "signed-context",
            }
        finally:
            await provider.aclose()

    asyncio.run(check())
