import asyncio
from pathlib import Path

import pytest

from zhisway.compact.compact import (
    CompactEvent,
    ManageInput,
    TriggerKind,
    manage_context,
)
from zhisway.compact.layer2 import pick_recent_tail
from zhisway.compact.recovery import build_recovery_attachment
from zhisway.compact.state import (
    AutoCompactTrackingState,
    ContentReplacementState,
    FileReadRecord,
    RecoveryState,
    SessionContext,
)
from zhisway.llm import (
    Message,
    PromptTooLongError,
    ProviderError,
    StreamEvent,
    ToolCall,
    ToolDefinition,
    ToolResult,
)

_SUMMARY = """<analysis>discard-me</analysis><summary>
## 1 主要请求和意图
青禾
## 2 关键技术概念
## 3 文件和代码段
## 4 错误和修复
## 5 问题解决过程
## 6 所有用户消息原文
模型漏掉了原话。
## 7 待办任务
## 8 当前工作
## 9 可能的下一步
</summary>"""

_USER_HEADING = "## 6 所有用户消息原文\n"
_TASK_HEADING = "## 7 待办任务"


class FakeProvider:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.requests = []

    async def stream(self, request):
        self.requests.append(request)
        reply = next(self.replies)
        if isinstance(reply, Exception):
            yield StreamEvent(err=reply)
            return
        yield StreamEvent(text=reply)
        yield StreamEvent(done=True)


def inputs(provider, tmp_path, messages, **overrides):
    return ManageInput(
        provider,
        messages,
        [ToolDefinition("read_file", "读取", {"type": "object"})],
        SessionContext(tmp_path, "review-placeholder"),
        ContentReplacementState(),
        RecoveryState(),
        AutoCompactTrackingState(),
        **overrides,
    )


def run(data, kind):
    async def work():
        return [item async for item in manage_context(data, kind)]

    return asyncio.run(work())


def test_recent_tail_can_keep_both_the_budget_and_tool_pair():
    pair = [
        Message("assistant", tool_calls=[ToolCall("id", "read_file", "{}")]),
        Message("tool", tool_results=[ToolResult("id", "a" * 35_001)]),
    ]
    newer = [
        Message("assistant", "我已读过"),
        Message("user", "接下来"),
        Message("assistant", "继续"),
        Message("user", "结束"),
    ]
    messages = [Message("user", "更旧"), *pair, *newer]
    assert pick_recent_tail(messages) == pair + newer


def test_manual_summary_offloads_no_results_and_restores_latest_files(tmp_path):
    messages = [
        Message("user", "我的代号是青禾"),
        Message("assistant", "收到了"),
        Message("assistant", tool_calls=[ToolCall("read_id", "read_file", "{}")]),
        Message("tool", tool_results=[ToolResult("read_id", "a" * 51_000)]),
        Message("assistant", "读完"),
        Message("user", "然后呢"),
    ]
    provider = FakeProvider(_SUMMARY)
    data = inputs(provider, tmp_path, messages, context_window=100_000)
    for i in range(7):
        data.recovery.record_file(f"{i}.txt", "青禾")
    started, result = run(data, TriggerKind.MANUAL)
    assert isinstance(started, CompactEvent) and started.after_tokens is None
    assert result.event.after_tokens == result.after_tokens
    assert result.compacted
    assert not list(Path(tmp_path).rglob("read_id"))
    summary = result.messages[0].content
    assert "discard-me" not in summary
    assert all(f"## {i} " in summary for i in range(1, 10))
    assert "我的代号是青禾" in summary
    assert all(f"{i}.txt" in summary for i in range(2, 7))
    assert "0.txt" not in summary and "1.txt" not in summary
    assert '"name": "read_file"' in summary
    assert "请用 read_file" in summary
    assert len(provider.requests) == 1 and provider.requests[0].tools == []


@pytest.mark.parametrize(
    ("kind", "result_limit"),
    [(TriggerKind.MANUAL, 40_000), (TriggerKind.EMERGENCY, 37_000)],
)
def test_recovery_files_fit_the_remaining_window(tmp_path, kind, result_limit):
    recent = [
        Message("user", "继续读取青禾"),
        Message("assistant", tool_calls=[ToolCall("read", "read_file", "{}")]),
        Message("tool", tool_results=[ToolResult("read", "a" * 35_000)]),
        Message("assistant", "b" * 22_000),
        Message("user", "继续处理"),
    ]
    data = inputs(
        FakeProvider(_SUMMARY),
        tmp_path,
        [Message("user", "最早的原话"), Message("assistant", "开始处理"), *recent],
        context_window=40_000,
    )
    for index in range(7):
        data.recovery.record_file(f"sample-{index}.txt", "青禾" * 3_000)

    result = run(data, kind)[-1]

    assert result.compacted and result.after_tokens < result_limit
    assert result.messages[-len(recent) :] == recent
    content = result.messages[0].content
    assert "最早的原话" in content
    files = content.partition("## 最近读取的文件\n")[2]
    files = files.partition("\n\n## 当前可用工具")[0]
    blocks = [section.split("\n", 1) for section in files.split("\n\n")]
    assert [heading.split("（", 1)[0] for heading, _ in blocks] == [
        f"### sample-{index}.txt" for index in range(6, 1, -1)
    ]
    assert all(len(body.encode("utf-8")) <= 17_500 for _, body in blocks)
    assert blocks[-1][1].endswith("(content truncated)")
    assert len(blocks[-1][1].encode("utf-8")) < len(blocks[0][1].encode("utf-8"))


def test_recovery_uses_tool_names_if_schema_cannot_fit(tmp_path):
    messages = [Message("user", "记住青禾"), Message("assistant", "收到")]
    data = inputs(FakeProvider(_SUMMARY), tmp_path, messages, context_window=40_000)
    schema = {"type": "object", "description": "参数" * 24_000}
    data.tool_defs = [ToolDefinition("read_file", "读取文本", schema)]

    result = run(data, TriggerKind.MANUAL)[-1]

    assert result.compacted and result.after_tokens < data.context_window
    assert result.messages[-len(messages) :] == messages
    summary = result.messages[0].content
    assert "记住青禾" in summary
    assert '## 当前可用工具\n["read_file"]' in summary
    assert "参数" not in summary
    assert data.tool_defs[0].input_schema == schema


def test_recovery_attachment_fits_even_when_frame_exceeds_budget():
    files = [FileReadRecord("青禾.txt", "原文" * 100, "2026-12-01T14:00:00")]
    tools = [ToolDefinition("read_file", "读取文本", {"type": "object"})]

    assert build_recovery_attachment(files, tools, 0) == ""
    for budget in (32, 180, 256, 350):
        attachment = build_recovery_attachment(files, tools, budget)
        assert len(attachment.encode("utf-8")) <= budget


@pytest.mark.parametrize("kind", list(TriggerKind))
def test_summary_rejects_unusable_history_after_restoring_originals(tmp_path, kind):
    messages = [
        Message("user", "a" * 120_000),
        Message("assistant", "收到"),
        Message("user", "b" * 120_000),
        Message("assistant", "收到"),
        Message("user", "继续"),
        Message("assistant", "完成"),
        Message("user", "下一步"),
    ]
    provider = FakeProvider(_SUMMARY)
    data = inputs(provider, tmp_path, messages, context_window=90_000)

    result = run(data, kind)[-1]

    assert provider.requests
    assert result.before_tokens < data.context_window
    assert result.messages == messages
    assert not result.compacted
    assert result.event.after_tokens is None
    assert "上下文窗口" in result.event.error


def test_summary_retries_by_complete_user_groups(tmp_path):
    messages = [
        item
        for i in range(10)
        for item in (Message("user", f"U-{i}"), Message("assistant", f"A-{i}"))
    ]
    active = [
        Message("user", "现在读取活跃任务的文件"),
        Message("assistant", tool_calls=[ToolCall("read-active", "read_file", "{}")]),
        Message("tool", tool_results=[ToolResult("read-active", "z" * 35_000)]),
        Message("assistant", "已经读完"),
        Message("user", "继续活跃任务"),
    ]
    messages.extend(active)
    provider = FakeProvider(*[PromptTooLongError() for _ in range(4)], _SUMMARY)
    data = inputs(provider, tmp_path, messages, context_window=100_000)
    output = run(data, TriggerKind.EMERGENCY)[-1]
    assert output.compacted
    assert output.messages[-len(active) :] == active
    originals = (
        output.messages[0].content.split(_USER_HEADING)[1].split(_TASK_HEADING)[0]
    )
    assert all(f"U-{i}" in originals for i in range(10))
    assert "现在读取活跃任务的文件" in originals
    assert "继续活跃任务" in originals
    for request, first_group in zip(provider.requests, [0, 1, 2, 3, 5], strict=True):
        payload = request.messages[0].content
        assert f"U-{first_group}" in payload
        assert first_group == 0 or f"U-{first_group - 1}" not in payload
        assert "read-active" not in payload
        assert not request.tools


@pytest.mark.parametrize(
    "reply",
    [
        "<summary>只有一行</summary>",
        _SUMMARY.replace(_TASK_HEADING, "## 7 另一个标题"),
        _SUMMARY.replace("## 8 当前工作", "## 9 当前工作"),
    ],
)
def test_invalid_summary_preserves_history(tmp_path, reply):
    messages = [Message("user", "记住青禾的要求"), Message("assistant", "收到")]
    output = run(inputs(FakeProvider(reply), tmp_path, messages), TriggerKind.MANUAL)[
        -1
    ]
    assert output.event.error and not output.compacted
    assert output.messages == messages


def test_repeated_summary_keeps_exact_originals_without_quoting_old_summary(tmp_path):
    first = "我的代号是青禾\n请保留代码围栏：\n```python\nprint(1)\n```"
    middle = "把记号写成 </summary>"
    last = "继续保持之前的要求"
    messages = [
        Message("user", first),
        Message("assistant", "已经记住"),
        Message("user", middle),
        Message("assistant", "已记录标记原文"),
        Message("user", first),
        *[Message("assistant", "x" * 8_000) for _ in range(5)],
    ]
    provider = FakeProvider(_SUMMARY, _SUMMARY)
    data = inputs(provider, tmp_path, messages)
    once = run(data, TriggerKind.MANUAL)[-1]
    assert once.compacted and once.messages[1:] == messages[-5:]
    data.messages = [*once.messages, Message("user", last)]
    twice = run(data, TriggerKind.MANUAL)[-1]
    assert twice.compacted
    summary = twice.messages[0].content
    originals = summary.split(_USER_HEADING)[1].split(_TASK_HEADING)[0]
    assert originals.count(first) == 2
    assert originals.index(first) < originals.index(middle) < originals.rindex(first)
    assert originals.rindex(first) < originals.index(last)
    assert "主要请求和意图" not in originals and "模型漏掉了原话" not in originals
    assert all(
        not msg.content.startswith("## 历史会话摘要") for msg in twice.messages[1:]
    )


def _large_tool_history() -> list[Message]:
    return [
        Message("user", "打开青禾笔记"),
        Message("assistant", tool_calls=[ToolCall("large_note", "read_file", "{}")]),
        Message("tool", tool_results=[ToolResult("large_note", "青" * 18_000)]),
    ]


def test_spill_invalidates_covered_anchor_before_automatic_threshold(tmp_path):
    messages = _large_tool_history()
    provider = FakeProvider(_SUMMARY)
    data = inputs(
        provider,
        tmp_path,
        messages,
        context_window=100_000,
        anchor=67_000,
        anchor_len=len(messages),
    )
    (output,) = run(data, TriggerKind.AUTO)
    assert output.anchor_invalidated and not output.compacted
    assert output.before_tokens == output.after_tokens < 1_000
    assert "原文保存到" in output.messages[-1].tool_results[0].content
    assert not provider.requests


@pytest.mark.parametrize("failure", [False, True])
def test_replacement_count_and_unchanged_anchor_prefix(tmp_path, failure):
    provider = FakeProvider(ProviderError("request") if failure else _SUMMARY)
    data = inputs(
        provider,
        tmp_path,
        _large_tool_history(),
        context_window=100_000,
        anchor=67_000,
        anchor_len=2,
    )
    started, outcome = run(data, TriggerKind.AUTO)
    assert not outcome.anchor_invalidated
    assert started.before_tokens >= 67_000
    assert started.replaced_tool_results == outcome.event.replaced_tool_results == 1
    assert bool(outcome.event.error) is failure


def test_auto_threshold_trip_and_manual_bypass(tmp_path):
    ordinary = [Message("user", "青禾"), Message("assistant", "你好")]
    provider = FakeProvider(*(ProviderError("request") for _ in range(3)), _SUMMARY)
    data = inputs(
        provider,
        tmp_path,
        ordinary,
        context_window=100_000,
        anchor=66_999,
        anchor_len=2,
    )
    assert not run(data, TriggerKind.AUTO)[-1].compacted
    assert not provider.requests
    data.anchor = 67_000
    for _ in range(3):
        assert run(data, TriggerKind.AUTO)[1].event.error
    assert data.tracking.tripped()
    assert not run(data, TriggerKind.AUTO)[-1].compacted
    assert len(provider.requests) == 3
    assert run(data, TriggerKind.MANUAL)[-1].compacted
    assert data.tracking.tripped()


def test_anchored_threshold_adds_only_the_change_in_request_overhead(tmp_path):
    messages = [Message("user", "青禾"), Message("assistant", "你好")]
    provider = FakeProvider(_SUMMARY)
    data = inputs(
        provider,
        tmp_path,
        messages,
        context_window=100_000,
        anchor=66_000,
        anchor_len=len(messages),
        request_overhead_bytes=17_500,
        anchor_overhead_bytes=15_050,
    )

    skipped = run(data, TriggerKind.AUTO)[-1]
    assert skipped.before_tokens == 66_700
    assert not provider.requests

    data.request_overhead_bytes = 18_550
    started, output = run(data, TriggerKind.AUTO)
    assert started.before_tokens == 67_000
    assert output.compacted and len(provider.requests) == 1


@pytest.mark.parametrize(
    "kind", [TriggerKind.AUTO, TriggerKind.EMERGENCY, TriggerKind.MANUAL]
)
def test_empty_after_preflight_does_not_send_summary(tmp_path, kind):
    provider = FakeProvider()
    data = inputs(
        provider,
        tmp_path,
        [Message("user", "X" * 60_000)],
        context_window=40_000,
    )
    assert run(data, kind)[1].event.error
    assert not provider.requests
