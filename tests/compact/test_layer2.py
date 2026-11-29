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
from zhisway.compact.state import (
    AutoCompactTrackingState,
    ContentReplacementState,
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
1. 主要请求和意图：青禾
2. 关键技术概念
3. 文件和代码段
4. 错误和修复
5. 问题解决过程
6. 用户消息原文：我的代号是青禾
7. 待办任务
8. 当前工作
9. 可能的下一步
</summary>"""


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
    assert all(f"{i}." in summary for i in range(1, 10))
    assert "我的代号是青禾" in summary
    assert all(f"{i}.txt" in summary for i in range(2, 7))
    assert "0.txt" not in summary and "1.txt" not in summary
    assert '"name": "read_file"' in summary
    assert "请用 read_file" in summary
    assert len(provider.requests) == 1 and provider.requests[0].tools == []


def test_summary_retries_by_complete_user_groups(tmp_path):
    messages = [
        item
        for i in range(10)
        for item in (Message("user", f"U-{i}"), Message("assistant", f"A-{i}"))
    ]
    provider = FakeProvider(*[PromptTooLongError() for _ in range(4)], _SUMMARY)
    data = inputs(provider, tmp_path, messages, context_window=100_000)
    output = run(data, TriggerKind.EMERGENCY)[-1]
    assert output.compacted
    for request, first_group in zip(provider.requests, [0, 1, 2, 3, 5], strict=True):
        payload = request.messages[0].content
        assert f"U-{first_group}" in payload
        assert first_group == 0 or f"U-{first_group - 1}" not in payload
        assert not request.tools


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
