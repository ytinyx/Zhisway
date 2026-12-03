import asyncio
import json
from pathlib import Path

import pytest
from test_worktree_manager import (
    git,
)
from test_worktree_manager import (
    repo as worktree_repo,  # noqa: F401
)

from zhisway.compact.state import SessionContext
from zhisway.llm import ToolCall
from zhisway.permission import Decision, Mode
from zhisway.permission.engine import new_engine
from zhisway.prompt.environment import gather_environment
from zhisway.tool import new_default_registry
from zhisway.tool.file_history import FileHistory, HistoryError
from zhisway.worktree.manager import Manager
from zhisway.worktree.session import Selection


def test_active_root_and_same_archive(request):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        manager = await Manager.open(repo)
        try:
            base = SessionContext.create(repo)
            tree = await manager.create("local", repo)
            selection = await Selection.capture(manager, base, tree, repo)
            selection.save(base)
            loaded = Selection.load(base)
            assert loaded == selection
            checked = await loaded.acquire(manager)
            context = base.in_checkout(checked.path, checked.id)
            assert context.session_dir == base.session_dir
            assert context.spill_dir == base.spill_dir
            assert context.fork().operation_root == checked.path
            assert context.operation_root == tree.path
            assert (
                Path(gather_environment("0", "fake", tree.path).working_dir)
                == tree.path
            )
            assert FileHistory(context).directory != FileHistory(base).directory
            with pytest.raises(HistoryError, match="工作树"):
                FileHistory(context).preview_checkpoint("", "")
            await manager.release(tree.name)
        finally:
            await manager.close()

    asyncio.run(run())


def test_six_tools_bind_actual_root(request):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        manager = await Manager.open(repo)
        try:
            tree = await manager.create("local", repo)
            (tree.path / "server.py").write_text("tree-only\n")
            registry = new_default_registry(repo).relocated(tree.path)
            tools = {
                "read_file": {"path": "server.py"},
                "glob": {"pattern": "server.py"},
                "grep": {"pattern": "tree-only", "glob": "*.py"},
                "bash": {"command": "echo shell>shell.txt"},
                "write_file": {"path": "isolated.txt", "content": "isolated"},
                "edit_file": {
                    "path": "isolated.txt",
                    "old_string": "isolated",
                    "new_string": "changed",
                },
            }
            for name, args in tools.items():
                result = await registry.execute(name, json.dumps(args))
                assert not result.is_error, (name, result.content)
                if name == "read_file":
                    assert "tree-only" in result.content
                if name == "write_file":
                    await registry.execute("read_file", '{"path":"isolated.txt"}')
            assert (tree.path / "isolated.txt").read_text() == "changed"
            assert (tree.path / "shell.txt").exists()
            assert not (repo / "shell.txt").exists()
        finally:
            await manager.close()

    asyncio.run(run())


def test_worktree_permissions_cannot_loosen_parent(request, tmp_path):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        local = repo / ".zhisway" / "settings.local.yaml"
        local.parent.mkdir()
        local.write_text(
            "permissions:\n  ask: ['Write(guard.txt)']\n", encoding="utf-8"
        )
        manager = await Manager.open(repo)
        try:
            tree = await manager.create("local", repo)
            (tree.path / ".zhisway" / "settings.local.yaml").write_text(
                "permissions:\n  allow: ['Write(guard.txt)']\n", encoding="utf-8"
            )
            parent = new_engine(repo, user_home=tmp_path / "home")
            child = parent.in_checkout(tree.path).refreshed()
            call = ToolCall("1", "write_file", '{"path":"guard.txt","content":"x"}')
            assert child.check(Mode.BYPASS, call)[0] is Decision.ASK
            allowed = ToolCall("2", "write_file", '{"path":"other.txt","content":"x"}')
            child.persist_local_allow(allowed)
            assert "other.txt" not in local.read_text()
            git(repo, "status", "--porcelain")
        finally:
            await manager.close()

    asyncio.run(run())


def test_tracked_checkout_rules_do_not_authorize_first_call(request):
    repo = request.getfixturevalue("worktree_repo")
    settings = repo / ".zhisway" / "settings.local.yaml"
    settings.parent.mkdir()
    settings.write_text(
        "permissions:\n  allow: ['Write(granted.txt)']\n", encoding="utf-8"
    )
    origin = repo / "origin"
    origin.mkdir()
    parent = new_engine(origin, user_home=repo / "fake-home")
    isolated = parent.in_checkout(repo, local_enabled=False)
    call = ToolCall("1", "write_file", '{"path":"granted.txt","content":"x"}')
    assert isolated.check(Mode.DEFAULT, call)[0] is Decision.ASK


def test_active_worktree_reads_only_its_archived_spill(request):
    from test_subagent_runner import Scripted

    from zhisway.agent import Agent
    from zhisway.agent.runtime import SessionRuntime
    from zhisway.compact.layer1 import spill_single

    repo = request.getfixturevalue("worktree_repo")

    async def run():
        manager = await Manager.open(repo)
        try:
            tree = await manager.create("local", repo)
            own = SessionContext.create(repo).in_checkout(tree.path, tree.id)
            other = SessionContext.create(repo)
            agent = Agent(
                Scripted(),
                new_default_registry(tree.path),
                runtime=SessionRuntime(own, 128_000),
                permission_engine=new_engine(repo).in_checkout(tree.path),
            )
            for context, text, expect_error in (
                (own, "own spill", False),
                (other, "private other spill", True),
            ):
                spill = spill_single(context, "probe", text)
                path = spill.relative_to(repo).as_posix()
                call = ToolCall("test", "read_file", json.dumps({"path": path}))
                result = await agent._execute(
                    call, agent._bind_call(call), None, Mode.DEFAULT
                )
                assert result.is_error is expect_error
                if not expect_error:
                    assert text in result.content
        finally:
            await manager.close()

    asyncio.run(run())
