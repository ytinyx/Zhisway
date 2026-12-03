import asyncio

import pytest


def test_move_keeps_worker_and_slot():
    from zhisway.subagent.tasks import TaskManager

    async def scenario():
        manager = TaskManager()
        release = asyncio.Event()
        calls = []

        async def run(task, text):
            calls.append((task.id, text))
            await release.wait()
            return text

        first = manager.start("front", run, "work", owner="parent")
        for index in range(3):
            manager.start(f"back-{index}", run, "work", background=True)
        with pytest.raises(ValueError, match="4"):
            manager.start("extra", run, "extra", background=True)
        await asyncio.sleep(0)
        assert manager.move(first, "moved_to_background")
        assert not manager.move(first, "timed_out_to_background")
        assert first.handoff.result() == "moved_to_background"
        await manager.cancel_where(
            lambda task: task.cancel_with_parent and task.owner == "parent"
        )
        assert first.status == "running"
        release.set()
        await manager.wait(first)
        assert first.result == "work"
        assert calls.count((first.id, "work")) == 1
        assert str(first.id) in manager.notices.select(4096)[0].text
        await manager.close()

    asyncio.run(scenario())


def test_resume_preserves_id_and_terminal_notifications():
    from zhisway.subagent.tasks import TaskManager

    async def scenario():
        manager = TaskManager()

        async def run(_task, prompt):
            return prompt

        task = manager.start("name", run, "first", background=True, name="release")
        await manager.wait(task)
        assert manager.resumable("release") is task
        manager.resume(task, "second", owner="other")
        with pytest.raises(ValueError):
            manager.resumable("release")
        await manager.wait(task)
        assert task.round == 2 and task.result == "second"
        assert [note.key for note in manager.notices.select(4096)] == [
            (task.id, 1),
            (task.id, 2),
        ]
        waiting = manager.start(
            "wait", lambda *_: asyncio.Event().wait(), "", background=True
        )
        assert manager.stop(waiting.id)
        assert manager.stop(waiting.id)
        await manager.wait(waiting)
        assert waiting.status == "cancelled"
        await manager.close()

    asyncio.run(scenario())


def test_completion_reminders_select_complete_encoded_prefix():
    from zhisway.subagent.notifications import TaskNoticeQueue

    queue = TaskNoticeQueue()
    queue.add("one", 1, "completed", "</task-notification>first")
    queue.add("two", 1, "failed", "故障")
    first = queue.select(4096)[0]
    assert len(queue.select(len(first.text.encode("utf-8")))) == 1
    assert first.text.count("</task-notification>") == 1
    queue.consume((first,))
    assert [note.key for note in queue.select(4096)] == [("two", 1)]


def test_eviction_preserves_unsent_notifications_and_rewind_ownership():
    from zhisway.subagent.tasks import MAX_RETAINED, TaskManager

    async def scenario():
        manager = TaskManager()

        async def run(_task, prompt):
            return prompt

        first = manager.start(
            "first", run, "text", owner="removed-turn", background=True
        )
        await manager.wait(first)
        for _ in range(MAX_RETAINED):
            current = manager.start("next", run, "data", owner="keep", background=True)
            await manager.wait(current)
        with pytest.raises(ValueError, match="没有"):
            manager.get(first.id)
        assert manager.notices.select(262144)[0].key == (first.id, 1)
        await manager.discard_turns({"keep"})
        assert all(
            notice.key[0] != first.id for notice in manager.notices.select(262144)
        )
        await manager.close()

    asyncio.run(scenario())


def test_task_cancel_settles_an_unanswered_approval():
    from zhisway.agent.event import ApprovalRequest
    from zhisway.subagent.tasks import TaskManager

    async def scenario():
        manager = TaskManager()
        prompt = asyncio.get_running_loop().create_future()
        ready = asyncio.Event()

        async def run(task, _text):
            task.approval = ApprovalRequest("write", "", "needs approval", prompt)
            ready.set()
            await asyncio.Event().wait()
            return "done"

        task = manager.start("waiting", run, "", background=True)
        await ready.wait()
        assert manager.stop(task.id)
        await manager.wait(task)
        assert prompt.cancelled()
        await manager.close()

    asyncio.run(scenario())
