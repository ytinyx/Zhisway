import asyncio
import json
from dataclasses import asdict
from math import ceil

import httpx2 as httpx
import pytest
from test_agent import _anthropic_stream, _openai_stream, _run_agent, _ScriptProvider

from zhisway.agent import Agent
from zhisway.agent.runtime import SessionRuntime
from zhisway.compact.compact import TriggerKind
from zhisway.compact.state import SessionContext
from zhisway.compact.token import message_chars
from zhisway.config import ProviderConfig
from zhisway.conversation import Conversation
from zhisway.llm import (
    PromptTooLongError,
    ProviderError,
    StreamEvent,
    ToolCall,
    ToolResult,
    Usage,
    new_provider,
)
from zhisway.permission.engine import new_engine
from zhisway.tool import Registry, Result, new_default_registry
from zhisway.tool.read_file import ReadFileTool

_SUMMARY = """<analysis>discard</analysis><summary>
## 1 主要请求和意图
此前用代号青禾沟通。继续回答最新问题。
## 2 关键技术概念
## 3 文件和代码段
## 4 错误和修复
## 5 问题解决过程
## 6 所有用户消息原文
## 7 待办任务
## 8 当前工作
## 9 可能的下一步
</summary>"""


def test_history_replacement_copies_input_and_output():
    convo = Conversation()
    convo.add_user("青禾")
    items = convo.messages()
    convo.replace_messages(items)
    items[0].content = "本地改动"
    exposed = convo.messages()
    exposed[0].content = "读端改动"
    assert convo.messages()[0].content == "青禾"


def test_agent_spill_can_be_read_back_with_full_text(tmp_path):
    (tmp_path / "note.txt").write_bytes(
        ("START\r\n" + "青禾" * 14_000 + "\nEND").encode("utf-8")
    )
    runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
    readback = (
        (runtime.session.spill_dir / "read_original").relative_to(tmp_path).as_posix()
    )

    class Provider:
        name = "Fixture"
        model = "mock"

        def __init__(self):
            self.requests = []

        async def stream(self, request):
            self.requests.append(request)
            index = len(self.requests)
            if index in (1, 2):
                path = "note.txt" if index == 1 else readback
                call_id = "read_original" if index == 1 else "read_spill"
                yield StreamEvent(
                    done=True,
                    tool_calls=[
                        ToolCall(call_id, "read_file", json.dumps({"path": path}))
                    ],
                    finish_reason="tool_calls",
                )
            else:
                yield StreamEvent(text="找到了结尾 END")
                yield StreamEvent(usage=Usage(3000, 9))
                yield StreamEvent(done=True)

    provider = Provider()
    engine = new_engine(tmp_path, user_home=tmp_path / "home")
    agent = Agent(
        provider,
        new_default_registry(tmp_path),
        runtime=runtime,
        permission_engine=engine,
    )
    convo = Conversation()
    assert asyncio.run(_run_agent(agent, convo, "读青禾"))[-1].done
    assert len(provider.requests) == 3
    preview = provider.requests[1].messages[-1].tool_results[0].content
    assert "原文保存到" in preview and "\\tool-results\\" not in preview
    restored = provider.requests[2].messages[-1].tool_results[0].content
    assert restored.endswith("END") and "青禾" * 14_000 in restored
    assert [path.name for path in runtime.session.spill_dir.iterdir()] == [
        "read_original"
    ]
    files = runtime.recovery.snapshot()
    assert len(files) == 1 and files[0].path == "note.txt"
    assert files[0].content.startswith("START\r\n青禾")
    assert runtime.anchor == 3009 and runtime.anchor_len == len(convo.messages())


@pytest.mark.parametrize(
    ("tool_name", "large_definition"),
    [("read_sample", False), ("read_file", False), ("read_file", True)],
)
def test_agent_keeps_running_with_twelve_medium_tool_results(
    tmp_path, tool_name, large_definition
):
    context_window = 50_000

    class MediumOutputTool:
        category = "read"

        def name(self):
            return "read_sample"

        def description(self):
            return "返回合成测试材料"

        def parameters(self):
            return {"type": "object", "properties": {}}

        async def execute(self, args):
            return Result("a" * 30_000)

    class LargeDefinitionTool(MediumOutputTool):
        def name(self):
            return "extended_lookup"

        def description(self):
            return "query guidelines " * 1_200

    class Provider:
        name = model = "fixture"

        def __init__(self):
            self.completed_calls = 0
            self.summary_inputs = []

        async def stream(self, request):
            if not request.tools:
                self.summary_inputs.append(request.messages[0].content)
                yield StreamEvent(text=_SUMMARY, done=True)
                return
            for index, message in enumerate(request.messages):
                if message.tool_results:
                    assert index > 0
                    assert [result.tool_call_id for result in message.tool_results] == [
                        call.id for call in request.messages[index - 1].tool_calls
                    ]
            tools = json.dumps(
                [asdict(tool) for tool in request.tools], ensure_ascii=False
            )
            surrounding = (
                request.system.stable
                + request.system.environment
                + request.reminder
                + tools
            )
            tokens = ceil(
                (message_chars(request.messages) + len(surrounding.encode("utf-8")))
                / 3.5
            )
            if tokens >= context_window:
                yield StreamEvent(err=PromptTooLongError())
                return
            if self.completed_calls == 12:
                yield StreamEvent(text="全部完成", done=True)
                return
            self.completed_calls += 1
            path = f"sample-{self.completed_calls:02d}.txt"
            args = json.dumps({"path": path}) if tool_name == "read_file" else "{}"
            yield StreamEvent(
                done=True,
                tool_calls=[ToolCall(f"call-{self.completed_calls}", tool_name, args)],
                finish_reason="tool_calls",
                usage=Usage(tokens, 1),
            )

    provider = Provider()
    registry = Registry()
    if tool_name == "read_file":
        for number in range(1, 13):
            (tmp_path / f"sample-{number:02d}.txt").write_bytes(b"a" * 29_993)
        registry.register(ReadFileTool(tmp_path))
    else:
        registry.register(MediumOutputTool())
    if large_definition:
        registry.register(LargeDefinitionTool())
    runtime = SessionRuntime(SessionContext.create(tmp_path), context_window)
    conv = Conversation()
    events = asyncio.run(
        _run_agent(Agent(provider, registry, runtime=runtime), conv, "读取材料")
    )

    assert events[-1].done
    assert conv.messages()[-1].content == "全部完成"
    assert provider.completed_calls == 12
    assert any(
        event.compact is not None
        and event.compact.after_tokens is not None
        and event.compact.after_tokens < event.compact.before_tokens
        for event in events
    )
    assert not list(runtime.session.spill_dir.iterdir())
    if tool_name == "read_file":
        assert "sample-12.txt" in conv.messages()[0].content
        assert "读取材料" in conv.messages()[0].content
        assert any("此前用代号青禾沟通" in text for text in provider.summary_inputs[1:])
        assert all("## 最近读取的文件" not in text for text in provider.summary_inputs)


def test_compaction_recovers_the_last_meaningful_page_for_each_file(
    tmp_path, monkeypatch
):
    from zhisway.permission import Mode

    (tmp_path / "notes.txt").write_bytes("前言\r\n青禾\r\n结尾\r\n".encode())
    (tmp_path / "empty.txt").touch()
    pages = [("notes.txt", 0), ("alias.txt", 1), ("empty.txt", 0), ("notes.txt", 9)]
    original_bind = Agent._bind_call

    def bind(agent, call):
        bound = original_bind(agent, call)
        if bound is not None and bound.name == "read_file":
            args = json.loads(bound.input)
            if args["path"] == "alias.txt":
                args["path"] = "notes.txt"
                bound = ToolCall(bound.id, bound.name, json.dumps(args))
        return bound

    monkeypatch.setattr(Agent, "_bind_call", bind)

    class Provider:
        name = model = "fixture"

        def __init__(self):
            self.reads = enumerate(pages)

        async def stream(self, request):
            if not request.tools:
                yield StreamEvent(text=_SUMMARY, done=True)
                return
            read = next(self.reads, None)
            if read is None:
                yield StreamEvent(text="读取完成", done=True)
                return
            index, (path, offset) = read
            args = json.dumps({"path": path, "offset": offset, "limit": 1})
            yield StreamEvent(
                done=True,
                tool_calls=[ToolCall(f"read-{index}", "read_file", args)],
                finish_reason="tool_calls",
            )

    runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
    agent = Agent(Provider(), new_default_registry(tmp_path), runtime=runtime)
    conv = Conversation()

    async def check():
        events = await _run_agent(agent, conv, "分段阅读文件")
        assert events[-1].done
        assert [
            (row.path, row.start_line, row.content)
            for row in runtime.recovery.snapshot()
        ] == [
            ("empty.txt", 1, ""),
            ("notes.txt", 2, "青禾\r\n"),
        ]
        updates = [event async for event in agent.run_force_compact(conv, Mode.DEFAULT)]
        assert updates[-1].after_tokens is not None

    asyncio.run(check())
    file_block = conv.messages()[0].content.partition("## 最近读取的文件\n")[2]
    file_block = file_block.partition("\n\n## 当前可用工具")[0]
    assert any(
        line.startswith("### notes.txt（") and "从第 2 行起" in line
        for line in file_block.splitlines()
    )
    assert "青禾\r\n" in file_block
    assert "前言" not in file_block and "结尾" not in file_block
    assert "alias.txt" not in file_block


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
@pytest.mark.parametrize("fail_again", [False, True])
def test_agent_emergency_retries_the_same_question_through_both_sdks(
    tmp_path, monkeypatch, protocol, fail_again
):
    from anthropic import AsyncAnthropic
    from openai import AsyncOpenAI

    from zhisway.llm import anthropic_provider, openai_provider

    requests = []

    def reply(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1 or (len(requests) == 3 and fail_again):
            return httpx.Response(
                400, json={"error": {"message": "Prompt is too long"}}
            )
        text = _SUMMARY if len(requests) == 2 else "记住了青禾"
        stream = (
            _openai_stream(text=text)
            if protocol == "openai"
            else _anthropic_stream(text)
        )
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=stream
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    if protocol == "openai":
        monkeypatch.setattr(
            openai_provider,
            "AsyncOpenAI",
            lambda **opts: AsyncOpenAI(http_client=client, **opts),
        )
    else:
        monkeypatch.setattr(
            anthropic_provider,
            "AsyncAnthropic",
            lambda **opts: AsyncAnthropic(http_client=client, **opts),
        )

    async def check():
        provider = new_provider(
            ProviderConfig("Fixture", protocol, "placeholder", "mock")
        )
        runtime = SessionRuntime(SessionContext.create(tmp_path), 100_000)
        convo = Conversation()
        for index in range(8):
            convo.add_user(f"旧任务 {index} " + "x" * 6000)
            convo.add_assistant(f"旧过程 {index} " + "x" * 3000)
        before = convo.messages()
        runtime.anchor = 7000
        runtime.anchor_len = len(before)
        try:
            agent = Agent(provider, new_default_registry(tmp_path), runtime=runtime)
            events = await _run_agent(agent, convo, "记得刚才的青禾吗")
        finally:
            await provider.aclose()
        if fail_again:
            assert isinstance(events[-1].err, PromptTooLongError)
            assert convo.messages() == before
            assert (runtime.anchor, runtime.anchor_len) == (7000, len(before))
        else:
            assert events[-1].done
            assert convo.messages()[-1].content == "记住了青禾"
        assert [e.compact.trigger for e in events if e.compact is not None] == [
            TriggerKind.EMERGENCY,
            TriggerKind.EMERGENCY,
        ]

    asyncio.run(check())
    assert len(requests) == 3
    assert "tools" not in requests[1]
    assert requests[0]["tools"] == requests[-1]["tools"]
    assert "记得刚才的青禾吗" in str(requests[-1]["messages"])
    assert "旧任务 0" in str(requests[-1]["messages"])
    assert "旧过程 0" not in str(requests[-1]["messages"])
    assert "discard" not in str(requests[-1]["messages"])


def test_manual_success_already_has_committed_history(tmp_path):
    from zhisway.permission import Mode

    async def check():
        cancel = asyncio.Event()
        convo = Conversation()
        convo.add_user("青禾")
        convo.add_assistant("收到")
        provider = _ScriptProvider([StreamEvent(text=_SUMMARY), StreamEvent(done=True)])
        runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
        agent = Agent(provider, new_default_registry(tmp_path), runtime=runtime)
        async for event in agent.run_force_compact(convo, Mode.DEFAULT, cancel):
            assert not event.error
            if event.after_tokens is not None:
                assert convo.messages()[0].content.startswith("## 历史会话摘要")
                cancel.set()

    asyncio.run(check())


def test_agent_recomputes_covered_anchor_when_reapplying_spill_after_failure(tmp_path):
    async def check():
        convo = Conversation()
        convo.add_user("打开青禾笔记")
        convo.add_assistant_with_tool_calls(
            "", [ToolCall("read_old", "read_file", "{}")]
        )
        convo.add_tool_results([ToolResult("read_old", "青" * 18_000)])
        convo.add_assistant("读到了")
        initial = convo.messages()
        runtime = SessionRuntime(SessionContext.create(tmp_path), 100_000)
        runtime.anchor, runtime.anchor_len = 67_000, convo.length()
        provider = _ScriptProvider(
            [StreamEvent(err=ProviderError("request"))],
            [StreamEvent(text="原文已保存"), StreamEvent(done=True)],
        )
        agent = Agent(provider, new_default_registry(tmp_path), runtime=runtime)

        failed = await _run_agent(agent, convo, "第一次追问")
        assert failed[-1].err is not None and not any(e.compact for e in failed)
        assert convo.messages() == initial
        assert (runtime.anchor, runtime.anchor_len) == (67_000, len(initial))

        succeeded = await _run_agent(agent, convo, "再问一次")
        assert succeeded[-1].done and not any(e.compact for e in succeeded)
        assert len(provider.requests) == 2
        assert "原文保存到" in convo.messages()[2].tool_results[0].content
        assert (runtime.anchor, runtime.anchor_len) == (0, 0)

    asyncio.run(check())


def test_provider_cannot_reuse_a_spilled_response_id(tmp_path):
    (tmp_path / "first.txt").write_text("A" * 60_000, encoding="utf-8")
    (tmp_path / "second.txt").write_text("B" * 60_000, encoding="utf-8")
    runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
    provider = _ScriptProvider(
        *[
            [
                StreamEvent(
                    done=True,
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall("repeated", "read_file", json.dumps({"path": path}))
                    ],
                )
            ]
            for path in ("first.txt", "second.txt")
        ],
        [StreamEvent(text="完成"), StreamEvent(done=True)],
    )
    agent = Agent(provider, new_default_registry(tmp_path), runtime=runtime)
    result = asyncio.run(_run_agent(agent, Conversation(), "读取两个测试文本"))
    assert result[-1].err.kind == "protocol"
    assert len(provider.requests) == 2
    assert (
        (runtime.session.spill_dir / "repeated")
        .read_text(encoding="utf-8")
        .endswith("A" * 20)
    )
    assert [item.path for item in runtime.recovery.snapshot()] == ["first.txt"]
