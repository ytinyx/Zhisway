import asyncio
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from zhisway.worktree.manager import Manager, WorktreeError
from zhisway.worktree.slug import flatten


def git(cwd: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


@pytest.fixture()
def repo(tmp_path):
    git(tmp_path, "init", "-b", "main")
    git(tmp_path, "config", "user.name", "Worktree Test")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    (tmp_path / "server.py").write_text("baseline\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("/.zhisway/\n*.env\n", encoding="utf-8")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    return tmp_path


@pytest.mark.parametrize(
    "name", ["../etc", "..", "a//b", "a ", "NUL.txt", "a.", "a+b", "a\\b"]
)
def test_invalid_slug(name):
    with pytest.raises(ValueError):
        flatten(name)


def test_creation_reuse_and_origin(repo):
    async def run():
        manager = await Manager.open(repo)
        (repo / "server.py").write_text("local-only\n", encoding="utf-8")
        tree = await manager.create("team/alice", repo)
        assert tree.path == repo / ".zhisway" / "worktrees" / "team+alice"
        assert tree.branch == "worktree-team+alice"
        assert tree.path.joinpath("server.py").read_text() == "baseline\n"
        assert tree.base_commit == git(repo, "rev-parse", "HEAD")
        await manager.close()

        manager = await Manager.open(repo)
        try:
            assert (await manager.create("team/alice", repo)).id == tree.id
            with pytest.raises(WorktreeError):
                await manager.create("Team/Alice", repo)
            git(repo, "branch", "worktree-orphan")
            with pytest.raises(WorktreeError):
                await manager.create("orphan", repo)
            assert git(repo, "rev-parse", "worktree-orphan") == tree.base_commit
        finally:
            await manager.close()

    asyncio.run(run())


def test_remove_protects_changes_and_occupancy(repo):
    async def run():
        manager = await Manager.open(repo)
        try:
            tree = await manager.create("alice", repo)
            (tree.path / "private.env").write_text("probe", encoding="utf-8")
            with pytest.raises(WorktreeError):
                await manager.remove("alice")
            await manager.acquire("alice")
            with pytest.raises(WorktreeError):
                await manager.remove("alice", discard=True)
            await manager.release("alice")
            report = await manager.remove("alice", discard=True)
            assert report.directory_removed and report.branch_removed
            assert not tree.path.exists()
            assert not git(repo, "branch", "--list", tree.branch)
        finally:
            await manager.close()

    asyncio.run(run())


def test_temp_sweep_keeps_occupied_and_changed(repo):
    async def run():
        manager = await Manager.open(repo)
        try:
            clean = await manager.create("agent-a0000001", repo, manual=False)
            busy = await manager.create("agent-a0000002", repo, manual=False)
            dirty = await manager.create("agent-a0000003", repo, manual=False)
            manual = await manager.create("agent-a0000004", repo)
            await manager.acquire(busy.name)
            (dirty.path / "server.py").write_text("edited", encoding="utf-8")
            removed = await manager.sweep(now=datetime.now(UTC) + timedelta(days=2))
            assert removed == [clean.name]
            assert all(item.path.exists() for item in (busy, dirty, manual))
            await manager.release(busy.name)
        finally:
            await manager.close()

    asyncio.run(run())


def test_keeps_new_commits_and_detached_branch(repo):
    async def run():
        manager = await Manager.open(repo)
        try:
            tree = await manager.create("alice", repo)
            git(tree.path, "commit", "--allow-empty", "-m", "new")
            with pytest.raises(WorktreeError):
                await manager.remove(tree.name)
            git(tree.path, "checkout", "--detach")
            with pytest.raises(WorktreeError):
                await manager.remove(tree.name, discard=True)
            assert tree.path.exists()
        finally:
            await manager.close()

    asyncio.run(run())
