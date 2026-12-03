import asyncio
import json

import pytest
from test_agent import (
    _anthropic_provider,
    _anthropic_stream,
    _openai_provider,
    _openai_stream,
    _ScriptProvider,
)
from test_context_runtime import _SUMMARY
from test_memory import change, extract, memory

from zhisway.agent import Agent
from zhisway.agent.runtime import SessionRuntime
from zhisway.conversation import Conversation
from zhisway.llm import Message, ProviderError, StreamEvent, ToolCall, ToolResult
from zhisway.llm.call_log import ModelCallLog
from zhisway.permission import Mode
from zhisway.session import SessionContext, SessionWriter, load_session
from zhisway.tool import Registry, new_default_registry


def test_callbacks_observe_independent_copies_and_silent_initial_history():
    events = []

    def appended(message):
        events.append(("add", message.role))
        message.content = "mutated"
        message.tool_calls.clear()

    def replaced(messages):
        events.append(("replace", len(messages)))
        messages.clear()

    original = [Message("user", "earlier")]
    convo = Conversation.from_messages(
        original, on_append=appended, on_replace=replaced
    )
    original[0].content = "mutated"
    assert not events and convo.messages()[0].content == "earlier"
    convo.add_assistant_with_tool_calls("", [ToolCall("id", "search", "{}")])
    convo.add_tool_results([ToolResult("id", "body")])
    convo.commit_turn([Message("assistant", "done")])
    snapshot = convo.messages()
    convo.replace_messages(snapshot)
    assert convo.messages() == snapshot and snapshot[1].tool_calls[0].id == "id"
    assert events == [
        ("add", "assistant"),
        ("add", "tool"),
        ("add", "assistant"),
        ("replace", 4),
    ]


def runtime_for(tmp_path, **kwargs):
    session = SessionContext.create(tmp_path)
    writer = SessionWriter.open(session)
    return SessionRuntime(session, 100_000, writer=writer, **kwargs)


async def run(runtime, convo, provider, question, **kwargs):
    agent = Agent(provider, Registry(), runtime=runtime)
    return [event async for event in agent.run(convo, question, **kwargs)]


def rows(runtime):
    path = runtime.session.session_dir / "conversation.jsonl"
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


def test_only_real_normally_stopped_turns_count_and_archive_incrementally(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("zhisway.agent.agent.MAX_ITERATIONS", 1)

    async def check():
        runtime = runtime_for(tmp_path)
        convo = Conversation()
        try:
            for origin, reason, answer, expected in [
                ("command", "end_turn", "command answer", "success"),
                ("user", "end_turn", "answer", "success"),
                ("user", "length", "unfinished", "truncated"),
                ("user", "stop", " ", "empty"),
                ("user", "max_tokens", "partial", "truncated"),
            ]:
                before = len(rows(runtime))
                events = await run(
                    runtime,
                    convo,
                    _ScriptProvider(
                        [StreamEvent(text=answer, done=True, finish_reason=reason)]
                    ),
                    "记住" + reason,
                    origin=origin,
                )
                assert events[-1].done
                checkpoint, *added = rows(runtime)[before:]
                assert checkpoint["type"] == "checkpoint"
                assert len(checkpoint["checkpoint"]) == 12
                assert [r["role"] for r in added] == ["user", "assistant"]
                assert added[0]["origin"] == origin and added[1]["outcome"] == expected
            cancel = asyncio.Event()
            cancel.set()
            await run(runtime, convo, _ScriptProvider(), "cancel", cancel=cancel)
            assert rows(runtime)[-1]["outcome"] == "cancelled"
            tool = StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[ToolCall("id", "unknown", "{}")],
            )
            await run(runtime, convo, _ScriptProvider([tool]), "limit")
            assert rows(runtime)[-1]["outcome"] == "limit"
            before = convo.messages()
            await run(
                runtime,
                convo,
                _ScriptProvider([StreamEvent(err=ProviderError("request"))]),
                "failed",
            )
            records = rows(runtime)
            assert (
                records[-1]["type"] == "rollback" and records[-1]["outcome"] == "error"
            )
            assert convo.messages() == before == load_session(runtime.session).messages
            assert [r["model"] for r in records if "model" in r] == ["stub"]
            assert (
                runtime.success_count
                == len(load_session(runtime.session).successful_turns)
                == 1
            )
        finally:
            await runtime.close_writer()

    asyncio.run(check())


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
def test_sdk_requests_have_distinct_memory_purpose_usage_and_reminders(
    tmp_path, monkeypatch, protocol
):
    mgr = memory(tmp_path)
    assert extract(mgr, [change()]) == {"a"}
    log = ModelCallLog(tmp_path)
    bodies = []
    texts = [
        '{"selected_memories":["project:project_knowledge_release.md"]}',
        "本轮完成",
        "[]",
        _SUMMARY,
    ]
    if protocol == "openai":
        provider = _openai_provider(
            monkeypatch, [_openai_stream(text=t) for t in texts], bodies, call_log=log
        )
    else:
        provider = _anthropic_provider(
            monkeypatch, [_anthropic_stream(t) for t in texts], bodies, call_log=log
        )

    async def check():
        runtime = runtime_for(
            tmp_path,
            memory=mgr,
            instructions="项目特殊约定",
            restore_reminder="会话相隔七小时",
        )
        agent = Agent(provider, new_default_registry(tmp_path), runtime=runtime)
        convo = Conversation()
        try:
            events = [e async for e in agent.run(convo, "记住这项发布约定", Mode.PLAN)]
            assert events[-1].done and len([e for e in events if e.usage]) == 1
            await runtime.scheduler.drain()
            compact = [e async for e in agent.run_force_compact(convo, Mode.NORMAL)]
            assert compact[-1].after_tokens is not None
            assert (
                rows(runtime)[-1]["type"] == "compact"
                and "turn_id" not in rows(runtime)[-1]
            )
            assert rows(runtime)[-1]["messages"][0]["message_type"] == "summary"
            assert load_session(runtime.session).messages == convo.messages()
        finally:
            await runtime.close_writer()
            await provider.aclose()
            log.close()

    asyncio.run(check())
    assert ["tools" in body for body in bodies] == [False, True, False, False]
    main = json.dumps(bodies[1], ensure_ascii=False)
    assert all(
        word in main
        for word in ["项目特殊约定", "发布约定", "青禾-正文专有", "会话相隔七小时"]
    )
    for other in [bodies[0], bodies[2], bodies[3]]:
        assert "会话相隔七小时" not in str(other)
    (logfile,) = (tmp_path / ".zhisway/logs").glob("*.jsonl")
    logs = [json.loads(line) for line in logfile.read_text("utf-8").splitlines()]
    assert [r["purpose"] for r in logs] == ["recall", "chat", "extract", "compact"]
    assert all(
        r["tokens"] == {"prompt_tokens": 12, "completion_tokens": 5} for r in logs
    )


def test_periodic_extract_during_next_turn_and_compact_keeps_original_snapshot(
    tmp_path,
):
    class Provider:
        model = name = "stub"

        def __init__(self):
            self.started, self.release = asyncio.Event(), asyncio.Event()
            self.extractions = []

        async def stream(self, request):
            if request.purpose == "extract":
                self.extractions.append(
                    json.loads(request.messages[0].content)["turns"]
                )
                self.started.set()
                await self.release.wait()
                text = "[]"
            elif request.purpose == "compact":
                text = _SUMMARY
            else:
                text = "收到"
            yield StreamEvent(text=text, done=True, finish_reason="stop")

    async def check():
        mgr, provider, convo = memory(tmp_path), Provider(), Conversation()
        runtime = runtime_for(tmp_path, memory=mgr)
        try:
            for i in range(1, 6):
                await run(runtime, convo, provider, f"问题{i}")
                assert not provider.extractions
            await asyncio.wait_for(provider.started.wait(), 2)
            await run(runtime, convo, provider, "问题6")
            agent = Agent(provider, Registry(), runtime=runtime)
            compact = [e async for e in agent.run_force_compact(convo, Mode.NORMAL)]
            assert compact[-1].after_tokens
            provider.release.set()
            await runtime.scheduler.drain()
            loaded = load_session(runtime.session)
            assert [t["user"] for t in provider.extractions[0]] == [
                f"问题{i}" for i in range(1, 6)
            ]
            assert loaded.processed_turn_ids == {
                t.turn_id for t in loaded.successful_turns[:-1]
            }
            assert loaded.messages == convo.messages()
        finally:
            provider.release.set()
            await runtime.close_writer()

    asyncio.run(check())


@pytest.mark.parametrize("locked", [False, True])
def test_switched_session_progress_is_written_only_to_existing_unlocked_archive(
    tmp_path, locked
):
    from zhisway.agent.runtime import ExtractionScheduler

    async def check():
        scheduler = ExtractionScheduler()
        memory_manager = memory(tmp_path)
        started = asyncio.Event()
        release = asyncio.Event()

        class Provider:
            model = name = "stub"

            async def stream(self, request):
                if request.purpose == "extract":
                    started.set()
                    await release.wait()
                    yield StreamEvent(text="[]", done=True, finish_reason="stop")
                else:
                    yield StreamEvent(text="answer", done=True, finish_reason="stop")

        old = runtime_for(tmp_path, memory=memory_manager, scheduler=scheduler)
        await run(old, Conversation(), Provider(), "remember this")
        await asyncio.wait_for(started.wait(), 2)
        current = runtime_for(tmp_path, memory=memory_manager, scheduler=scheduler)
        scheduler.activate(current)
        await old.close_writer()
        other_owner = SessionWriter.open(old.session) if locked else None
        try:
            release.set()
            await scheduler.drain()
            assert not rows(current)
            loaded = load_session(old.session)
            assert bool(loaded.processed_turn_ids) is not locked
            restored = SessionRuntime(
                old.session, 100_000, memory=memory_manager, scheduler=scheduler
            )
            restored.restore_state(loaded)
            assert restored.success_count == 1
            assert list(restored.pending_turns) == (
                [loaded.successful_turns[0].turn_id] if locked else []
            )
        finally:
            if other_owner is not None:
                await other_owner.aclose()
            await current.close_writer()

    asyncio.run(check())


def test_shutdown_cancels_explicit_model_at_deadline_and_keeps_turn_pending(tmp_path):
    async def check():
        started, stopped = asyncio.Event(), asyncio.Event()

        class Provider:
            model = name = "stub"

            async def stream(self, request):
                if request.purpose == "extract":
                    started.set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        stopped.set()
                yield StreamEvent(text="answer", done=True, finish_reason="stop")

        runtime = runtime_for(tmp_path, memory=memory(tmp_path))
        try:
            await run(runtime, Conversation(), Provider(), "Memo 这个约定")
            await asyncio.wait_for(started.wait(), 2)
            assert runtime.scheduler.has_explicit
            await asyncio.wait_for(runtime.scheduler.shutdown(timeout=0.01), 1)
            assert stopped.is_set() and not runtime.scheduler.has_explicit
            assert not load_session(runtime.session).processed_turn_ids
        finally:
            await runtime.close_writer()

    asyncio.run(check())


def test_rollback_after_emergency_snapshot_restores_previous_history_on_disk(tmp_path):
    from zhisway.llm import PromptTooLongError

    async def check():
        runtime = runtime_for(tmp_path)
        convo = Conversation()
        try:
            await run(
                runtime,
                convo,
                _ScriptProvider(
                    [StreamEvent(text="prior", done=True, finish_reason="stop")]
                ),
                "first",
            )
            original = convo.messages()
            failed = _ScriptProvider(
                [StreamEvent(err=PromptTooLongError())],
                [StreamEvent(text=_SUMMARY, done=True)],
                [StreamEvent(err=ProviderError("request"))],
            )
            events = await run(runtime, convo, failed, "new")
            assert events[-1].err
            user, snapshot, rollback = rows(runtime)[-3:]
            assert [r["type"] for r in (user, snapshot, rollback)] == [
                "message",
                "compact",
                "rollback",
            ]
            assert user["turn_id"] == snapshot["turn_id"] == rollback["turn_id"]
            assert (
                load_session(runtime.session).messages == original == convo.messages()
            )
        finally:
            await runtime.close_writer()

    asyncio.run(check())


def test_tool_chain_is_durable_before_second_model_response(tmp_path):
    async def check():
        runtime = runtime_for(tmp_path)
        waiting, release = asyncio.Event(), asyncio.Event()

        class Provider:
            name = model = "stub"

            async def stream(self, request):
                if request.messages[-1].role == "user":
                    yield StreamEvent(
                        done=True,
                        finish_reason="tool_calls",
                        tool_calls=[
                            ToolCall("a", "missing", "{}"),
                            ToolCall("b", "missing", "{}"),
                        ],
                    )
                else:
                    waiting.set()
                    await release.wait()
                    yield StreamEvent(text="done", done=True, finish_reason="stop")

        convo = Conversation()
        task = asyncio.create_task(run(runtime, convo, Provider(), "read"))
        try:
            await asyncio.wait_for(waiting.wait(), 2)
            assert not convo.messages()
            loaded = load_session(runtime.session)
            assert [m.role for m in loaded.messages] == ["user", "assistant", "tool"]
            assert [r.tool_call_id for r in loaded.messages[-1].tool_results] == [
                "a",
                "b",
            ]
            assert loaded.discard_range is None
        finally:
            release.set()
            await task
            await runtime.close_writer()

    asyncio.run(check())


def test_cancel_waits_for_in_progress_index_repair_without_consuming_restore_reminder(
    tmp_path, monkeypatch
):
    import threading

    mgr = memory(tmp_path)
    started, release = threading.Event(), threading.Event()
    original = mgr.index_text

    def slow_index():
        started.set()
        assert release.wait(3)
        return original()

    monkeypatch.setattr(mgr, "index_text", slow_index)

    async def check():
        runtime = runtime_for(tmp_path, memory=mgr, restore_reminder="prior session")
        cancel = asyncio.Event()
        task = asyncio.create_task(
            run(runtime, Conversation(), _ScriptProvider(), "read", cancel=cancel)
        )
        try:
            assert await asyncio.to_thread(started.wait, 2)
            cancel.set()
            done, _ = await asyncio.wait([task], timeout=0.1)
            assert not done
            release.set()
            assert (await task)[-1].done
            assert runtime.restore_reminder == "prior session"
            assert rows(runtime)[-1]["outcome"] == "cancelled"
        finally:
            release.set()
            await task
            await runtime.close_writer()

    asyncio.run(check())


def test_recall_budget_skips_whole_oversized_item_and_keeps_one_time_restore(tmp_path):
    mgr = memory(tmp_path)
    assert extract(
        mgr,
        [
            change(slug="long", body="BIG_MARKER" + "云" * 2600),
            change(slug="small", body="小条目细节"),
        ],
    )

    class Provider:
        model = name = "stub"

        def __init__(self):
            self.purposes = []
            self.chats = []

        async def stream(self, request):
            self.purposes.append(request.purpose)
            if request.purpose == "recall":
                text = json.dumps(
                    {
                        "selected_memories": [
                            f"project:project_knowledge_{s}.md"
                            for s in ("long", "small")
                        ]
                    }
                )
            else:
                self.chats.append(request)
                if len(self.chats) == 1:
                    yield StreamEvent(
                        done=True,
                        finish_reason="tool_calls",
                        tool_calls=[ToolCall("q", "missing", "{}")],
                    )
                    return
                text = "done"
            yield StreamEvent(text=text, done=True, finish_reason="stop")

    async def check():
        runtime = runtime_for(tmp_path, memory=mgr, restore_reminder="七小时之前")
        runtime.context_window = 1600
        convo, provider = Conversation(), Provider()
        try:
            await run(runtime, convo, provider, "查阅", mode=Mode.PLAN)
            await run(runtime, convo, provider, "执行计划", origin="command")
            assert provider.purposes == ["recall", "chat", "chat", "chat"]
            first, second, command = [r.reminder for r in provider.chats]
            assert "七小时之前" in first and "七小时之前" not in second
            for reminder in (first, second):
                assert "小条目细节" in reminder and "BIG_MARKER" not in reminder
                assert "计划" in reminder
            assert "小条目细节" not in command
            assert all(
                "七小时之前" not in m.content and "小条目细节" not in m.content
                for m in convo.messages()
            )
        finally:
            await runtime.close_writer()

    asyncio.run(check())


@pytest.mark.parametrize("first_ok", [True, False])
def test_queued_extraction_keeps_provider_selected_at_each_trigger(tmp_path, first_ok):
    async def check():
        started, release = asyncio.Event(), asyncio.Event()

        class Provider:
            model = name = "stub"

            def __init__(self, pause=False):
                self.pause = pause
                self.users = []

            async def stream(self, request):
                if request.purpose == "extract":
                    self.users += [
                        t["user"]
                        for t in json.loads(request.messages[0].content)["turns"]
                    ]
                    if self.pause:
                        started.set()
                        await release.wait()
                    text = "invalid" if self.pause and not first_ok else "[]"
                else:
                    text = "done"
                yield StreamEvent(text=text, done=True, finish_reason="stop")

        runtime = runtime_for(tmp_path, memory=memory(tmp_path))
        convo = Conversation()
        a, b, c = Provider(True), Provider(), Provider()
        try:
            await run(runtime, convo, a, "记住一")
            await asyncio.wait_for(started.wait(), 2)
            await run(runtime, convo, b, "记住二")
            await run(runtime, convo, c, "记住三")
            await run(runtime, convo, b, "记住四")
            release.set()
            await runtime.scheduler.drain()
            assert (a.users, b.users, c.users) == (
                ["记住一"],
                ["记住二", "记住四"],
                ["记住三"],
            )
            if not first_ok:
                assert [t.user for t in runtime.pending_turns.values()] == ["记住一"]
                await run(runtime, convo, c, "第五次普通提问")
                await runtime.scheduler.drain()
                assert c.users == ["记住三", "记住一", "第五次普通提问"]
            assert not runtime.pending_turns
        finally:
            release.set()
            await runtime.close_writer()

    asyncio.run(check())


def test_resume_and_manual_compact_budget_include_outstanding_restore_reminder(
    tmp_path,
):
    async def check():
        runtime = runtime_for(tmp_path, memory=memory(tmp_path), instructions="约定")
        agent = Agent(_ScriptProvider(), Registry(), runtime=runtime)
        try:
            base = await agent.request_overhead(Mode.PLAN)
            runtime.restore_reminder = "七小时之前"
            with_restore = await agent.request_overhead(Mode.PLAN)
            assert with_restore - base == 2 + len("七小时之前".encode())
            assert runtime.restore_reminder == "七小时之前"
        finally:
            await runtime.close_writer()

    asyncio.run(check())


def test_small_window_explicit_turns_each_get_a_request_before_shutdown(tmp_path):
    async def check():
        first, release, last, finish = (asyncio.Event() for _ in range(4))

        class Provider:
            name = model = "stub"

            def __init__(self):
                self.packets = []

            async def stream(self, request):
                if request.purpose == "extract":
                    users = [
                        t["user"].split()[0]
                        for t in json.loads(request.messages[0].content)["turns"]
                    ]
                    self.packets.append(users)
                    if users == ["记住1"]:
                        first.set()
                        await release.wait()
                    elif users == ["记住3"]:
                        last.set()
                        await finish.wait()
                    text = "[]"
                else:
                    text = "回复" * 100
                yield StreamEvent(text=text, done=True, finish_reason="stop")

        runtime = runtime_for(tmp_path, memory=memory(tmp_path))
        runtime.context_window = 550
        provider, convo = Provider(), Conversation()
        closing = None
        try:
            for i in range(1, 4):
                await run(runtime, convo, provider, f"记住{i} " + "很长" * 100)
                if i == 1:
                    await asyncio.wait_for(first.wait(), 2)
            assert runtime.scheduler.has_explicit
            closing = asyncio.create_task(runtime.scheduler.shutdown(timeout=4))
            release.set()
            waiter = asyncio.create_task(last.wait())
            try:
                await asyncio.wait(
                    (waiter, closing), timeout=2, return_when=asyncio.FIRST_COMPLETED
                )
                assert provider.packets == [["记住1"], ["记住2"], ["记住3"]]
                assert (
                    last.is_set()
                    and runtime.scheduler.has_explicit
                    and not closing.done()
                )
            finally:
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
            finish.set()
            await closing
            assert not runtime.scheduler.has_explicit and not runtime.pending_turns
            assert len(load_session(runtime.session).processed_turn_ids) == 3
        finally:
            release.set()
            finish.set()
            if closing is not None:
                await closing
            await runtime.close_writer()

    asyncio.run(check())
