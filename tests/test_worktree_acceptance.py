import asyncio
import json
from pathlib import Path

from test_hook_tui import wait_idle
from test_subagent_catalog import put as put_role
from test_subagent_runner import Scripted
from test_subagent_tui import make_app
from test_worktree_manager import git
from test_worktree_manager import repo as worktree_repo  # noqa: F401

from zhisway.llm import StreamEvent, ToolCall
from zhisway.session import load_session
from zhisway.subagent.definition import parse_role


def test_invalid_isolation_does_not_become_shared_checkout():
    data = (
        b"---\nname: writer\ndescription: fixture\nisolation: typo\n---\nInstructions"
    )
    try:
        parse_role(data, "project", frozenset())
    except ValueError as error:
        assert "isolation" in str(error)
    else:
        raise AssertionError("Invalid isolation was accepted")


def test_esc_preserves_tree_and_dirty_result(request, monkeypatch):
    repo = request.getfixturevalue("worktree_repo")
    put_role(repo, "writer", "tools: [write_file]\nisolation: worktree\n")
    local = repo / ".zhisway" / "settings.local.yaml"
    local.write_text(
        "permissions:\n  allow: ['Write(child-only.txt)']\n", encoding="utf-8"
    )

    async def run():
        entered, release = asyncio.Event(), asyncio.Event()

        class Provider(Scripted):
            async def stream(self, request):
                request.mark_dispatched()
                last = request.messages[-1]
                if request.purpose == "subagent":
                    if not last.tool_results:
                        yield StreamEvent(
                            tool_calls=[
                                ToolCall(
                                    "write-child",
                                    "write_file",
                                    '{"path":"child-only.txt","content":"child"}',
                                )
                            ],
                            done=True,
                            finish_reason="tool_calls",
                        )
                        return
                    assert not last.tool_results[0].is_error
                    entered.set()
                    await release.wait()
                    yield StreamEvent(
                        text="child finished", done=True, finish_reason="stop"
                    )
                elif last.content == "launch":
                    yield StreamEvent(
                        tool_calls=[
                            ToolCall(
                                "call",
                                "agent",
                                '{"description":"fixture","prompt":"write","subagent_type":"writer","name":"writer"}',
                            )
                        ],
                        done=True,
                        finish_reason="tool_calls",
                    )
                else:
                    yield StreamEvent(
                        text="main continues", done=True, finish_reason="stop"
                    )

        app = make_app(repo, monkeypatch, Provider())
        async with app.run_test(size=(120, 32)) as pilot:
            await app.submit("launch")
            await asyncio.wait_for(entered.wait(), 8)
            task = app._foreground_task
            tree = Path(task.workspace["path"])
            assert (tree / "child-only.txt").read_text() == "child"
            assert not (repo / "child-only.txt").exists()
            await pilot.press("escape")
            await wait_idle(app)
            assert task is app._runtime.tasks.list()[0] and tree.is_dir()
            release.set()
            await app._runtime.tasks.wait(task)
            assert task.status == "completed"
            assert task.workspace["state"] == "kept" and tree.is_dir()
            await app.submit("continue main")
            await wait_idle(app)
        archived = load_session(app._session)
        replies = [
            json.loads(item.content)
            for message in archived.messages
            for item in message.tool_results
            if item.tool_call_id == "call"
        ]
        assert replies == [{"task_id": task.id, "status": "moved_to_background"}]

    asyncio.run(run())


def test_background_clean_resume_recreates_from_original_base(request, monkeypatch):
    repo = request.getfixturevalue("worktree_repo")
    put_role(repo, "reader", "tools: [read_file]\nisolation: worktree\n")
    base = git(repo, "rev-parse", "HEAD")

    class Provider(Scripted):
        async def stream(self, request):
            request.mark_dispatched()
            last = request.messages[-1]
            if request.purpose == "subagent":
                yield StreamEvent(text="child result", done=True, finish_reason="stop")
            elif last.content == "launch":
                yield StreamEvent(
                    tool_calls=[
                        ToolCall(
                            "d",
                            "agent",
                            '{"description":"fixture","prompt":"read","subagent_type":"reader","run_in_background":true,"name":"reader"}',
                        )
                    ],
                    done=True,
                    finish_reason="tool_calls",
                )
            elif last.content == "resume":
                yield StreamEvent(
                    tool_calls=[
                        ToolCall(
                            "r", "send_message", '{"name":"reader","message":"again"}'
                        )
                    ],
                    done=True,
                    finish_reason="tool_calls",
                )
            else:
                yield StreamEvent(text="main", done=True, finish_reason="stop")

    async def run():
        app = make_app(repo, monkeypatch, Provider())
        async with app.run_test(size=(120, 32)):
            await app.submit("launch")
            await wait_idle(app)
            (task,) = app._runtime.tasks.list()
            await app._runtime.tasks.wait(task)
            initial = dict(task.workspace)
            assert initial["state"] == "removed" and initial["base_commit"] == base
            assert not Path(initial["path"]).exists()
            git(repo, "commit", "--allow-empty", "-m", "advance")
            await app.submit("resume")
            await wait_idle(app)
            await app._runtime.tasks.wait(task)
            assert task.round == 2 and task.status == "completed"
            assert task.workspace["path"] == initial["path"]
            assert task.workspace["base_commit"] == base
            assert task.workspace["state"] == "removed"
            assert not git(repo, "branch", "--list", initial["branch"])

    asyncio.run(run())


def test_timeout_moves_same_task_and_cancel_removes_clean_tree(request, monkeypatch):
    from zhisway.subagent import dispatch

    repo = request.getfixturevalue("worktree_repo")
    put_role(repo, "reader", "tools: [read_file]\nisolation: worktree\n")
    monkeypatch.setattr(dispatch, "AUTO_BACKGROUND_SECONDS", 0.01)

    async def run():
        entered = asyncio.Event()

        class Provider(Scripted):
            async def stream(self, request):
                request.mark_dispatched()
                if request.purpose == "subagent":
                    entered.set()
                    await asyncio.Event().wait()
                elif request.messages[-1].content == "launch":
                    yield StreamEvent(
                        tool_calls=[
                            ToolCall(
                                "timeout",
                                "agent",
                                '{"description":"fixture","prompt":"read","subagent_type":"reader"}',
                            )
                        ],
                        done=True,
                        finish_reason="tool_calls",
                    )
                else:
                    yield StreamEvent(text="main", done=True, finish_reason="stop")

        app = make_app(repo, monkeypatch, Provider())
        async with app.run_test(size=(120, 32)):
            await app.submit("launch")
            await wait_idle(app)
            await asyncio.wait_for(entered.wait(), 8)
            (task,) = app._runtime.tasks.list()
            tree = Path(task.workspace["path"])
            assert tree.is_dir()
            assert app._runtime.tasks.stop(task.id)
            await app._runtime.tasks.wait(task)
            assert task.status == "cancelled"
            assert task.workspace["state"] == "removed" and not tree.exists()
        archive = load_session(app._session)
        assert any(
            json.loads(item.content)
            == {"task_id": task.id, "status": "timed_out_to_background"}
            for message in archive.messages
            for item in message.tool_results
            if item.tool_call_id == "timeout"
        )

    asyncio.run(run())


def test_two_background_trees_and_rejected_resume_keep_old_result(request, monkeypatch):
    repo = request.getfixturevalue("worktree_repo")
    put_role(repo, "writer", "tools: [write_file]\nisolation: worktree\n")
    local = repo / ".zhisway" / "settings.local.yaml"
    local.write_text(
        "permissions:\n  allow: ['Write(parallel.txt)']\n", encoding="utf-8"
    )

    async def run():
        second_round = asyncio.Event()
        waiting = set()
        main_replies = []

        class Provider(Scripted):
            async def stream(self, request):
                request.mark_dispatched()
                last = request.messages[-1]
                if request.purpose == "subagent":
                    tag = next(
                        msg.content.split()[-1]
                        for msg in request.messages
                        if msg.role == "user"
                    )
                    if not last.tool_results:
                        yield StreamEvent(
                            tool_calls=[
                                ToolCall(
                                    f"write-{tag}",
                                    "write_file",
                                    json.dumps(
                                        {"path": "parallel.txt", "content": tag}
                                    ),
                                )
                            ],
                            done=True,
                            finish_reason="tool_calls",
                        )
                    else:
                        assert not last.tool_results[0].is_error
                        waiting.add(tag)
                        if waiting == {"one", "two"}:
                            second_round.set()
                        await second_round.wait()
                        yield StreamEvent(text=tag, done=True, finish_reason="stop")
                elif last.content == "launch":
                    yield StreamEvent(
                        tool_calls=[
                            ToolCall(
                                f"d-{tag}",
                                "agent",
                                json.dumps(
                                    {
                                        "description": tag,
                                        "prompt": tag,
                                        "subagent_type": "writer",
                                        "run_in_background": True,
                                        "name": tag,
                                    }
                                ),
                            )
                            for tag in ("one", "two")
                        ],
                        done=True,
                        finish_reason="tool_calls",
                    )
                elif last.content == "resume":
                    yield StreamEvent(
                        tool_calls=[
                            ToolCall(
                                "resume",
                                "send_message",
                                '{"name":"one","message":"again"}',
                            )
                        ],
                        done=True,
                        finish_reason="tool_calls",
                    )
                else:
                    main_replies.extend(last.tool_results)
                    yield StreamEvent(text="main", done=True, finish_reason="stop")

        app = make_app(repo, monkeypatch, Provider())
        async with app.run_test(size=(120, 32)):
            await app.submit("launch")
            await wait_idle(app)
            await asyncio.wait_for(second_round.wait(), 8)
            one, two = app._runtime.tasks.list()
            await asyncio.gather(
                app._runtime.tasks.wait(one), app._runtime.tasks.wait(two)
            )
            first, second = Path(one.workspace["path"]), Path(two.workspace["path"])
            assert first != second
            assert (first / "parallel.txt").read_text() == "one"
            assert (second / "parallel.txt").read_text() == "two"
            assert not (repo / "parallel.txt").exists()
            git(repo, "worktree", "remove", "--force", str(first))
            await app.submit("resume")
            await wait_idle(app)
            assert one.round == 1 and one.result == "one" and one.status == "completed"
            assert any(
                result.tool_call_id == "resume" and result.is_error
                for result in main_replies
            )

    asyncio.run(run())


def test_ordinary_child_stays_in_origin_after_parent_switches_tree(
    request, monkeypatch
):
    from zhisway.tool.file_history import FileHistory

    repo = request.getfixturevalue("worktree_repo")
    put_role(repo, "writer", "tools: [write_file]\n")
    (repo / ".zhisway" / "settings.local.yaml").write_text(
        "permissions:\n  allow: ['Write(origin-only.txt)']\n", encoding="utf-8"
    )

    class Provider(Scripted):
        async def stream(self, request):
            request.mark_dispatched()
            last = request.messages[-1]
            if request.purpose == "subagent":
                if last.content == "continue":
                    yield StreamEvent(
                        tool_calls=[
                            ToolCall(
                                "origin-write",
                                "write_file",
                                '{"path":"origin-only.txt","content":"in origin"}',
                            )
                        ],
                        done=True,
                        finish_reason="tool_calls",
                    )
                else:
                    yield StreamEvent(
                        text="worker complete", done=True, finish_reason="stop"
                    )
            elif last.content == "launch":
                yield StreamEvent(
                    tool_calls=[
                        ToolCall(
                            "dispatch",
                            "agent",
                            '{"description":"fixture","prompt":"initial","subagent_type":"writer","run_in_background":true,"name":"writer"}',
                        )
                    ],
                    done=True,
                    finish_reason="tool_calls",
                )
            elif last.content == "resume":
                yield StreamEvent(
                    tool_calls=[
                        ToolCall(
                            "resend",
                            "send_message",
                            '{"name":"writer","message":"continue"}',
                        )
                    ],
                    done=True,
                    finish_reason="tool_calls",
                )
            else:
                yield StreamEvent(text="main", done=True, finish_reason="stop")

    async def run():
        app = make_app(repo, monkeypatch, Provider())
        async with app.run_test(size=(120, 32)):
            await app.submit("/worktree create origin")
            await app.submit("/worktree create destination")
            await app.submit("/worktree enter origin")
            origin = app._session
            await app.submit("launch")
            await wait_idle(app)
            (task,) = app._runtime.tasks.list()
            await app._runtime.tasks.wait(task)
            await app.submit("/worktree exit")
            await app.submit("/worktree enter destination")
            await app.submit("resume")
            await wait_idle(app)
            await app._runtime.tasks.wait(task)
            assert (
                origin.operation_root / "origin-only.txt"
            ).read_text() == "in origin"
            assert not (app._session.operation_root / "origin-only.txt").exists()
            assert FileHistory(origin).head()

    asyncio.run(run())


def test_background_disabled_and_creation_failure(request, monkeypatch):
    from zhisway.worktree.models import WorktreeError

    repo = request.getfixturevalue("worktree_repo")
    put_role(repo, "reader", "tools: [read_file]\nisolation: worktree\n")
    child_requests = []
    tool_results = []

    class Provider(Scripted):
        async def stream(self, request):
            request.mark_dispatched()
            last = request.messages[-1]
            if request.purpose == "subagent":
                child_requests.append(request)
                yield StreamEvent(
                    text="completed isolated child", done=True, finish_reason="stop"
                )
            elif last.content in {"launch", "failing"}:
                yield StreamEvent(
                    tool_calls=[
                        ToolCall(
                            last.content,
                            "agent",
                            '{"description":"fixture","prompt":"read","subagent_type":"reader","run_in_background":true}',
                        )
                    ],
                    done=True,
                    finish_reason="tool_calls",
                )
            else:
                tool_results.extend(last.tool_results)
                yield StreamEvent(text="main", done=True, finish_reason="stop")

    async def run():
        app = make_app(repo, monkeypatch, Provider())
        app._subagent_background = False
        async with app.run_test(size=(120, 32)):
            await app.submit("launch")
            await wait_idle(app)
            assert not app._runtime.tasks.list()
            (successful,) = tool_results
            assert (
                successful.tool_call_id == "launch"
                and "completed isolated child" in successful.content
            )

            async def fail(*_args, **_kwargs):
                raise WorktreeError("synthetic checkout failure")

            monkeypatch.setattr(app._worktrees.manager, "create", fail)
            await app.submit("failing")
            await wait_idle(app)
            assert len(child_requests) == 1
            assert any(
                result.tool_call_id == "failing" and result.is_error
                for result in tool_results
            )

    asyncio.run(run())
