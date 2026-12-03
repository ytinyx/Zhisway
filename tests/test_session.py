import asyncio
import json
import os
import subprocess
import sys
import threading
from contextlib import asynccontextmanager

import pytest
from test_agent import (
    _anthropic_provider,
    _anthropic_stream,
    _openai_provider,
    _openai_stream,
    _run_agent,
    _ScriptProvider,
)

from zhisway import session as api
from zhisway.agent import Agent, Mode
from zhisway.compact.state import SessionContext
from zhisway.compact.summary_prompt import SummaryMessage
from zhisway.llm import Message, ToolCall, ToolResult
from zhisway.tool import Registry
from zhisway.tui.resume import prepare_resume


def append(ctx, *records, secrets=()):
    writer = api.SessionWriter.open(ctx, secrets=secrets)
    assert writer is not None
    try:
        for record in records:
            writer.append(record)
    finally:
        asyncio.run(writer.aclose())


def msg(role, text, turn="a", **kw):
    return api.Record("message", message=Message(role, text), turn_id=turn, **kw)


@asynccontextmanager
async def resumed_archive(project, provider, registry):
    (info,) = api.list_sessions(project)
    candidate = await prepare_resume(
        project,
        info,
        provider,
        registry,
        context_window=100_000,
        mode=Mode.DEFAULT,
        instructions="",
        memory=None,
    )
    try:
        yield candidate
    finally:
        await candidate.runtime.close_writer()


@pytest.mark.parametrize("snapshot", [(), (Message("assistant", "孤立答复"),)])
def test_resume_ignores_unrecoverable_boundary_and_its_discard_range(
    tmp_path, snapshot
):
    ctx = SessionContext.create(tmp_path)
    append(
        ctx,
        msg("user", "第一问", model="模型"),
        msg("assistant", "第一答", outcome="success"),
        api.Record("memory_processed", processed_turn_ids=("a",)),
        api.Record("resume_boundary", messages=snapshot, discard_range=(2, 2)),
        msg("user", "第二问", "b"),
        msg("assistant", "第二答", "b", outcome="success"),
    )

    async def check():
        async with resumed_archive(
            tmp_path, _ScriptProvider([]), Registry()
        ) as candidate:
            assert [m.content for m in candidate.conversation.messages()] == [
                "第一问",
                "第一答",
                "第二问",
                "第二答",
            ]
            assert candidate.runtime.success_count == 2
            assert set(candidate.runtime.pending_turns) == {"b"}
            (info,) = api.list_sessions(tmp_path)
            assert (info.title, info.model) == ("第一问", "模型")

    asyncio.run(check())


def test_resume_skips_rows_with_unpaired_surrogates_and_preserves_unicode(tmp_path):
    ctx = SessionContext.create(tmp_path)
    append(
        ctx,
        msg("user", "青禾🌾", model="模型🌾"),
        msg("assistant", "一答", outcome="success"),
    )
    bad = "\ud800"
    base = {"v": 1, "ts": 1, "type": "message", "role": "user", "content": "坏行"}
    rows = [
        dict(base, content=bad),
        dict(base, model=bad),
        dict(base, turn_id=bad),
        {
            "v": 1,
            "ts": 2,
            "type": "compact",
            "messages": [
                {
                    "role": "user",
                    "content": "坏摘要",
                    "message_type": "summary",
                    "omitted_user_messages": [bad],
                    "has_bridge": False,
                    "summary_end": None,
                },
            ],
        },
        {"v": 1, "ts": 2, "type": "memory_processed", "processed_turn_ids": ["a", bad]},
    ]
    with (ctx.session_dir / "conversation.jsonl").open("a", encoding="utf8") as file:
        for row in rows:
            file.write(json.dumps(row, ensure_ascii=True) + "\n")
    append(
        ctx, msg("user", "二问", "b"), msg("assistant", "二答", "b", outcome="success")
    )

    async def check():
        async with resumed_archive(
            tmp_path, _ScriptProvider([]), Registry()
        ) as candidate:
            assert [m.content for m in candidate.conversation.messages()] == [
                "青禾🌾",
                "一答",
                "二问",
                "二答",
            ]
            assert set(candidate.runtime.pending_turns) == {"a", "b"}
            assert api.list_sessions(tmp_path)[0].model == "模型🌾"

    asyncio.run(check())


@pytest.mark.parametrize("protocol", ["anthropic", "openai"])
@pytest.mark.parametrize(
    "bad_input", ["{", r'{"array":[{"key":"\ud800"}]}', "[]", '{"probe":NaN}']
)
def test_resume_repairs_unsendable_tool_input_before_sdk_request(
    tmp_path, monkeypatch, protocol, bad_input
):
    ctx = SessionContext.create(tmp_path)
    raw = '{ "path": "青禾🌾" }'
    valid = Message(
        "assistant",
        tool_calls=[ToolCall("valid", "read", raw), ToolCall("empty", "read", "")],
    )
    append(
        ctx,
        msg("user", "已有问题"),
        api.Record("message", valid, "a"),
        api.Record(
            "message",
            Message(
                "tool",
                tool_results=[ToolResult("valid", "青禾🌾"), ToolResult("empty", "空")],
            ),
            "a",
        ),
        msg("assistant", "有效答复", outcome="success"),
        msg("user", "未完成的问题", "b"),
        api.Record(
            "message",
            Message("assistant", tool_calls=[ToolCall("broken", "read", bad_input)]),
            "b",
        ),
        api.Record(
            "message",
            Message("tool", tool_results=[ToolResult("broken", "损坏批次")]),
            "b",
        ),
    )
    requests = []
    if protocol == "anthropic":
        provider = _anthropic_provider(
            monkeypatch, [_anthropic_stream("续答")], requests
        )
    else:
        provider = _openai_provider(
            monkeypatch, [_openai_stream(text="续答")], requests
        )

    async def check():
        registry = Registry()
        try:
            async with resumed_archive(tmp_path, provider, registry) as candidate:
                events = await _run_agent(
                    Agent(provider, registry, runtime=candidate.runtime),
                    candidate.conversation,
                    "继续",
                )
                assert events[-1].done
        finally:
            await provider.aclose()

    asyncio.run(check())
    (request,) = requests
    if protocol == "anthropic":
        blocks = [
            b
            for m in request["messages"]
            if isinstance(m["content"], list)
            for b in m["content"]
        ]
        assert [(b["id"], b["input"]) for b in blocks if b["type"] == "tool_use"] == [
            ("valid", {"path": "青禾🌾"}),
            ("empty", {}),
        ]
        assert [b["tool_use_id"] for b in blocks if b["type"] == "tool_result"] == [
            "valid",
            "empty",
        ]
    else:
        calls = [c for m in request["messages"] for c in m.get("tool_calls", [])]
        assert [(c["id"], c["function"]["arguments"]) for c in calls] == [
            ("valid", raw),
            ("empty", "{}"),
        ]
        assert [
            m["tool_call_id"] for m in request["messages"] if m["role"] == "tool"
        ] == ["valid", "empty"]
    rows = [
        json.loads(row)
        for row in (ctx.session_dir / "conversation.jsonl").read_bytes().splitlines()
    ]
    assert [
        row["discard_range"] for row in rows if row["type"] == "resume_boundary"
    ] == [[6, 7]]
    loaded = api.load_session(ctx)
    assert loaded.discard_range is None and loaded.messages[1] == valid
    assert loaded.messages[-2:] == [
        Message("user", "继续"),
        Message("assistant", "续答"),
    ]


def test_snapshot_preserves_summary_accounting_and_all_tool_ids(tmp_path):
    ctx = SessionContext.create(tmp_path)
    secret = 'known"key'
    summary = SummaryMessage(
        "user",
        secret + " 摘要\n附件",
        omitted_user_messages=(secret,),
        has_bridge=True,
        summary_end=len(secret + " 摘要"),
    )
    call = Message(
        "assistant",
        "查找",
        tool_calls=[ToolCall("r", "read", '{"path":"a"}'), ToolCall("s", "read", "{}")],
    )
    results = Message(
        "tool", tool_results=[ToolResult("r", "甲"), ToolResult("s", "错", True)]
    )
    append(
        ctx,
        msg("user", "我的问题", model="模型", ts=1),
        api.Record("message", message=call, turn_id="a", ts=2),
        api.Record("message", message=results, turn_id="a", ts=3),
        msg("assistant", "最终答案", outcome="success", ts=4),
    )
    assert api.load_session(ctx).messages == [
        Message("user", "我的问题"),
        call,
        results,
        Message("assistant", "最终答案"),
    ]
    append(
        ctx,
        api.Record(
            "compact",
            messages=(
                summary,
                Message("assistant", "已加载上下文摘要与恢复信息。"),
                Message("user", "我的问题"),
            ),
            ts=12,
        ),
        api.Record("memory_processed", processed_turn_ids=("a", "missing"), ts=22),
        msg("user", "自动指令", "b", origin="command", ts=5),
        msg("assistant", "执行", "b", outcome="success", ts=6),
        msg("user", "丢弃", "c", ts=200),
        api.Record(
            "compact",
            turn_id="c",
            messages=(SummaryMessage("user", "回退摘要"),),
            ts=201,
        ),
        api.Record("rollback", turn_id="c", ts=202),
        secrets=(secret,),
    )
    loaded = api.load_session(ctx)
    expected = SummaryMessage(
        "user",
        "[redacted] 摘要\n附件",
        omitted_user_messages=("[redacted]",),
        has_bridge=True,
        summary_end=len("[redacted] 摘要"),
    )
    assert loaded.messages == [
        expected,
        Message("assistant", "已加载上下文摘要与恢复信息。"),
        Message("user", "我的问题"),
        Message("user", "自动指令"),
        Message("assistant", "执行"),
    ]
    assert [(t.turn_id, t.user, t.assistant) for t in loaded.successful_turns] == [
        ("a", "我的问题", "最终答案")
    ]
    assert loaded.processed_turn_ids == {"a"}
    assert loaded.tool_ids == {"r", "s"}
    assert loaded.last_activity == 6
    (info,) = api.list_sessions(tmp_path)
    assert (info.title, info.model) == ("我的问题", "模型")
    assert info.size_bytes == (ctx.session_dir / "conversation.jsonl").stat().st_size


@pytest.mark.parametrize("ids", [[], ["r"], ["r", "r"], ["r", "other"]])
def test_bad_batch_can_be_repaired_and_continued_twice(tmp_path, ids):
    ctx = SessionContext.create(tmp_path)
    append(
        ctx,
        msg("user", "首题", model="测试", ts=1),
        api.Record(
            "message",
            turn_id="a",
            message=Message(
                "assistant",
                tool_calls=[ToolCall("r", "read", "{}"), ToolCall("s", "read", "{}")],
            ),
            ts=2,
        ),
    )
    if ids:
        append(
            ctx,
            api.Record(
                "message",
                turn_id="a",
                message=Message(
                    "tool", tool_results=[ToolResult(i, "结果") for i in ids]
                ),
                ts=3,
            ),
        )
    archive = ctx.session_dir / "conversation.jsonl"
    with archive.open("ab") as file:
        file.write(b'{"type":"half')
    append(ctx, msg("assistant", "不完整回合", outcome="success", ts=4))
    loaded = api.load_session(ctx)
    assert loaded.messages == [Message("user", "首题")]
    assert loaded.discard_range == (2, 4 + bool(ids))
    assert loaded.last_activity == 1 and not loaded.successful_turns
    assert loaded.tool_ids == {"r", "s"}
    append(
        ctx,
        api.Record(
            "resume_boundary",
            messages=tuple(loaded.messages),
            discard_range=loaded.discard_range,
        ),
        msg("user", "续问", "b", ts=20),
        msg("assistant", "继续", "b", ts=21),
        api.Record("turn_end", turn_id="b", outcome="success", ts=23),
    )
    loaded = api.load_session(ctx)
    assert loaded.discard_range is None and loaded.last_activity == 21
    assert [m.content for m in loaded.messages] == ["首题", "续问", "继续"]
    assert [t.turn_id for t in loaded.successful_turns] == ["b"]
    append(
        ctx,
        api.Record("resume_boundary", messages=tuple(loaded.messages)),
        api.Record("memory_processed", processed_turn_ids=("a", "b")),
    )
    assert api.load_session(ctx).processed_turn_ids == {"b"}


def test_invalid_snapshot_and_broken_lines_leave_valid_history(tmp_path):
    ctx = SessionContext.create(tmp_path)
    append(
        ctx,
        msg("user", "原文", ts=10),
        api.Record("compact", messages=(SummaryMessage("user", "有效快照"),)),
    )
    path = ctx.session_dir / "conversation.jsonl"
    base = json.loads(path.read_bytes().splitlines()[-1])
    bad = dict(
        base,
        messages=[
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "id", "name": "read", "input": "{}"}],
            }
        ],
    )
    with path.open("ab") as file:
        file.write(b"\xff\n" + json.dumps(bad).encode() + b'\n{"messages":')
    append(ctx, msg("assistant", "后来", ts=11))
    assert [m.content for m in api.load_session(ctx).messages] == ["有效快照", "后来"]


def test_list_and_expiration_recheck_activity_under_lock(tmp_path):
    now = 2000000000
    cutoff = now - 30 * 86400
    sessions = []
    for i, ts in enumerate([cutoff - 1, cutoff - 1, cutoff, now - 1]):
        ctx = SessionContext.create(tmp_path)
        append(
            ctx,
            msg("user", "长" * 60, model="模型", ts=ts),
            api.Record("memory_processed", processed_turn_ids=("a",), ts=now),
        )
        path = ctx.session_dir / "conversation.jsonl"
        os.utime(path, (100 + i, 100 + i))
        sessions.append(ctx)
    root = sessions[0].session_dir.parent
    old = root / "16666666-abcdef"
    old.mkdir()
    (old / "conversation.jsonl").write_bytes(path.read_bytes())
    blank = SessionContext.create(tmp_path)
    (blank.session_dir / "conversation.jsonl").write_bytes(b"broken")
    occupied = api.SessionWriter.open(sessions[1])
    try:
        infos = api.list_sessions(tmp_path)
        assert [i.session_id for i in infos] == [
            c.session_id for c in reversed(sessions)
        ]
        assert all(i.title == "长" * 49 + "…" for i in infos)
        assert api.cleanup_sessions(tmp_path, now=now) == 1
        assert not sessions[0].session_dir.exists()
        assert all(c.session_dir.is_dir() for c in sessions[1:] + [blank])
        assert old.is_dir()
    finally:
        asyncio.run(occupied.aclose())


def test_archive_open_io_error_releases_lock_and_child_process_cannot_contend(tmp_path):
    ctx = SessionContext.create(tmp_path)
    path = ctx.session_dir / "conversation.jsonl"
    path.mkdir()
    with pytest.raises(OSError):
        api.SessionWriter.open(ctx)
    path.rmdir()
    w = api.SessionWriter.open(ctx)
    try:
        code = """from pathlib import Path
from zhisway.compact.state import SessionContext
from zhisway.session import SessionWriter
import sys
print(SessionWriter.open(SessionContext.open(Path(sys.argv[1]), sys.argv[2])) is None)"""
        completed = subprocess.run(
            [sys.executable, "-c", code, str(tmp_path), ctx.session_id],
            capture_output=True,
            check=True,
            text=True,
        )
        assert completed.stdout.strip() == "True"
    finally:
        asyncio.run(w.aclose())


def test_close_keeps_lock_until_cancelled_inflight_write_finishes(
    tmp_path, monkeypatch
):
    ctx = SessionContext.create(tmp_path)
    writer = api.SessionWriter.open(ctx)
    entered, release = threading.Event(), threading.Event()
    fsync = os.fsync

    def delayed(fd):
        entered.set()
        assert release.wait(5)
        fsync(fd)

    monkeypatch.setattr(os, "fsync", delayed)

    async def run():
        task = asyncio.create_task(writer.append_async(msg("user", "写入中")))
        assert await asyncio.to_thread(entered.wait, 5)
        queued = asyncio.create_task(writer.append_async(msg("assistant", "已排队")))
        await asyncio.sleep(0)
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        closing = asyncio.create_task(writer.aclose())
        await asyncio.sleep(0)
        assert not closing.done()
        assert api.SessionWriter.open(ctx) is None
        release.set()
        await closing

    try:
        asyncio.run(run())
    finally:
        release.set()
        asyncio.run(writer.aclose())
    assert api.load_session(ctx).messages == [
        Message("user", "写入中"),
        Message("assistant", "已排队"),
    ]


def test_degraded_workspace_does_not_write_through_unsafe_paths(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / ".zhisway").write_text("家目录不可写", encoding="utf8")
    fallback = SessionContext.create(work)
    with pytest.raises(OSError):
        api.SessionWriter.open(fallback)
    assert api.list_sessions(work) == []
    assert api.cleanup_sessions(work) == 0


def test_archive_symlink_cannot_overwrite_or_delete_other_session(tmp_path):
    first = SessionContext.create(tmp_path)
    other = SessionContext.create(tmp_path)
    append(other, msg("user", "保留", ts=1))
    try:
        (first.session_dir / "conversation.jsonl").symlink_to(
            other.session_dir / "conversation.jsonl"
        )
    except OSError:
        pytest.skip("进程没有创建符号链接权限")
    with pytest.raises(OSError):
        api.SessionWriter.open(first)
    assert [s.session_id for s in api.list_sessions(tmp_path)] == [other.session_id]
    other_writer = api.SessionWriter.open(other)
    try:
        assert api.cleanup_sessions(tmp_path, now=2000000000) == 0
        assert first.session_dir.is_dir()
    finally:
        asyncio.run(other_writer.aclose())


def test_repair_retains_progress_for_previous_success_inside_discarded_tail(tmp_path):
    ctx = SessionContext.create(tmp_path)
    append(
        ctx,
        msg("user", "前一题"),
        msg("assistant", "已完成", outcome="success"),
        msg("user", "新题", "b"),
        api.Record(
            "message",
            message=Message("assistant", tool_calls=[ToolCall("r", "read", "{}")]),
            turn_id="b",
        ),
        api.Record("memory_processed", processed_turn_ids=("a", "b")),
    )
    before = api.load_session(ctx)
    assert before.processed_turn_ids == {"a"}
    append(
        ctx,
        api.Record(
            "resume_boundary",
            messages=tuple(before.messages),
            discard_range=before.discard_range,
        ),
    )
    after = api.load_session(ctx)
    assert after.processed_turn_ids == before.processed_turn_ids


def test_invalid_compact_cannot_erase_history(tmp_path):
    ctx = SessionContext.create(tmp_path)
    append(
        ctx,
        msg("user", "原问题"),
        api.Record("compact", messages=()),
        api.Record("compact", messages=(Message("assistant", "损坏的快照"),)),
    )
    assert [m.content for m in api.load_session(ctx).messages] == ["原问题"]


def test_split_tool_receipts_rebuild_single_provider_batch(tmp_path):
    ctx = SessionContext.create(tmp_path)
    call = Message(
        "assistant",
        tool_calls=[ToolCall("r", "read", "{}"), ToolCall("s", "read", "{}")],
    )
    result1, result2 = ToolResult("r", "甲"), ToolResult("s", "乙")

    def record(m):
        return api.Record("message", message=m, turn_id="a")

    append(
        ctx,
        msg("user", "读取"),
        record(call),
        record(Message("tool", tool_results=[result1])),
        record(Message("tool", tool_results=[result2])),
    )
    expected = [
        Message("user", "读取"),
        call,
        Message("tool", tool_results=[result1, result2]),
    ]
    assert api.load_session(ctx).messages == expected
    append(
        ctx,
        api.Record(
            "resume_boundary",
            messages=(
                expected[0],
                call,
                Message("tool", tool_results=[result1]),
                Message("tool", tool_results=[result2]),
            ),
        ),
    )
    assert api.load_session(ctx).messages == expected


def test_archives_and_locks_reject_regular_file_aliases(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = SessionContext.create(workspace)
    outside = tmp_path / "outside.txt"
    outside.write_text("保留", encoding="utf8")
    path = ctx.session_dir / "conversation.jsonl"
    path.hardlink_to(outside)
    with pytest.raises(OSError):
        api.SessionWriter.open(ctx)
    path.unlink()
    lock_dir = ctx.session_dir.parent / ".locks"
    lock_dir.mkdir(exist_ok=True)
    lock_path = lock_dir / (ctx.session_id + ".lock")
    lock_path.unlink(missing_ok=True)
    lock_path.hardlink_to(outside)
    with pytest.raises(OSError):
        api.SessionWriter.open(ctx)
    assert outside.read_text(encoding="utf8") == "保留"


def test_escaped_credentials_in_tool_arguments_stay_private_after_replay(tmp_path):
    ctx = SessionContext.create(tmp_path)
    secret = 'abc"123'
    call = ToolCall("one", "read", json.dumps({"path": secret}))
    append(
        ctx,
        msg("user", "读取"),
        api.Record("message", message=Message("assistant", tool_calls=[call])),
        api.Record(
            "message", message=Message("tool", tool_results=[ToolResult("one", "结果")])
        ),
        secrets=(secret,),
    )
    restored = api.load_session(ctx).messages
    assert json.loads(restored[1].tool_calls[0].input) == {"path": "[redacted]"}


def test_session_refresh_between_listing_and_lock_prevents_removal(
    tmp_path, monkeypatch
):
    from zhisway.session import cleanup

    ctx = SessionContext.create(tmp_path)
    append(ctx, msg("user", "旧题", ts=1))
    lock = cleanup.lock_session

    def renewed(target):
        append(ctx, msg("assistant", "刚续写", ts=2_000_000_000))
        return lock(target)

    monkeypatch.setattr(cleanup, "lock_session", renewed)
    assert api.cleanup_sessions(tmp_path, now=2_000_000_001) == 0
    assert api.load_session(ctx).messages[-1].content == "刚续写"


def test_exclusive_directory_creation_retries_colliding_suffix(tmp_path, monkeypatch):
    from uuid import UUID

    from zhisway.compact import state

    class Clock(state.datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 3, 9, 8, 7)

    suffixes = iter(["abcd", "abcd", "0001"])
    monkeypatch.setattr(state, "datetime", Clock)
    monkeypatch.setattr(state, "uuid4", lambda: UUID(hex=next(suffixes) + "0" * 28))
    first = SessionContext.create(tmp_path)
    (first.session_dir / "marker").write_text("首个目录")
    second = SessionContext.create(tmp_path)
    assert first.session_id == "20261203-090807-abcd"
    assert second.session_id == "20261203-090807-0001"
    assert (first.session_dir / "marker").read_text() == "首个目录"


def test_invalid_calendar_id_is_excluded_even_with_parseable_archive(tmp_path):
    ctx = SessionContext.create(tmp_path)
    append(ctx, msg("user", "保留", ts=1))
    invalid = ctx.session_dir.with_name("20261399-296060-abcd")
    ctx.session_dir.rename(invalid)
    assert api.list_sessions(tmp_path) == []
    assert api.cleanup_sessions(tmp_path, now=2_000_000_000) == 0
    assert invalid.is_dir()


def test_queued_archive_owns_messages_and_nested_tool_state_after_cancellation(
    tmp_path, monkeypatch
):
    ctx = SessionContext.create(tmp_path)
    writer = api.SessionWriter.open(ctx)
    entered, release = threading.Event(), threading.Event()
    fsync = os.fsync

    def delayed(fd):
        entered.set()
        assert release.wait(5)
        fsync(fd)

    monkeypatch.setattr(os, "fsync", delayed)
    question = Message("user", "原问题")
    request = Message("assistant", tool_calls=[ToolCall("read1", "read", "{}")])
    result = Message("tool", tool_results=[ToolResult("read1", "原结果")])

    async def run():
        writing = asyncio.create_task(writer.append_async(msg("user", "首条")))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            pending = [
                asyncio.create_task(
                    writer.append_async(api.Record("message", message=question))
                ),
                asyncio.create_task(
                    writer.append_async(
                        api.Record(
                            "resume_boundary", messages=(question, request, result)
                        )
                    )
                ),
            ]
            await asyncio.sleep(0)
            for observer in pending:
                observer.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await observer
            question.content = "调用方修改了问题"
            request.tool_calls[0].input = '{"changed":true}'
            result.tool_results[0].content = "调用方修改了结果"
            result.tool_results.clear()
        finally:
            release.set()
            await writing
            await writer.aclose()

    asyncio.run(run())
    raw = (ctx.session_dir / "conversation.jsonl").read_bytes().splitlines()
    assert json.loads(raw[1])["content"] == "原问题"
    assert api.load_session(ctx).messages == [
        Message("user", "原问题"),
        Message("assistant", tool_calls=[ToolCall("read1", "read", "{}")]),
        Message("tool", tool_results=[ToolResult("read1", "原结果")]),
    ]


@pytest.mark.parametrize("kind", ["compact", "resume_boundary"])
@pytest.mark.parametrize(
    "tail",
    [
        [],
        [Message("user", "本不应跳过的真实输入")],
        [Message("assistant", "用户可见的实际答案"), Message("user", "真实输入")],
        [Message("assistant", "已加载上下文摘要与恢复信息。")],
        [
            Message("assistant", "已加载上下文摘要与恢复信息。"),
            Message("assistant", "实际答案"),
        ],
    ],
)
def test_invalid_summary_bridge_falls_back_to_preceding_snapshot(tmp_path, kind, tail):
    ctx = SessionContext.create(tmp_path)
    old = SummaryMessage("user", "上一份有效摘要")
    broken = SummaryMessage("user", "损坏的摘要", has_bridge=True)
    append(
        ctx,
        msg("user", "原题"),
        api.Record("compact", messages=(old,)),
        msg("user", "仍然有效的续问", "b"),
        api.Record(kind, messages=(broken, *tail)),
        msg("assistant", "续答", "b"),
    )
    assert api.load_session(ctx).messages == [
        old,
        Message("user", "仍然有效的续问"),
        Message("assistant", "续答"),
    ]


@pytest.mark.parametrize("kind", ["compact", "resume_boundary"])
def test_misplaced_summary_in_snapshot_cannot_become_a_real_user_message(
    tmp_path, kind
):
    ctx = SessionContext.create(tmp_path)
    misplaced = SummaryMessage("user", "位置错误", has_bridge=True)
    append(
        ctx,
        msg("user", "原始对话"),
        api.Record(kind, messages=(SummaryMessage("user", "无效快照"), misplaced)),
    )
    assert api.load_session(ctx).messages == [Message("user", "原始对话")]
