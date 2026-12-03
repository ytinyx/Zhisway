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
            recent = await manager.create("agent-a0000005", repo, manual=False)
            pinned = await manager.create("agent-a0000007", repo, manual=False)
            foreign = manager.directory / "agent-a0000006"
            git(repo, "worktree", "add", "-b", "outside-zsw", str(foreign))
            await manager.acquire(pinned.name, retain=True)
            await manager.release(pinned.name)
            await manager.acquire(busy.name)
            (dirty.path / "server.py").write_text("edited", encoding="utf-8")
            when = datetime.now(UTC) + timedelta(days=2)
            recent.touched = when.isoformat()
            removed = await manager.sweep(now=when)
            assert removed == [clean.name]
            assert all(
                item.path.exists() for item in (busy, dirty, manual, recent, pinned)
            )
            assert foreign.is_dir()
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


def test_an_external_replacement_cannot_claim_original_identity(repo):
    async def run():
        manager = await Manager.open(repo)
        try:
            tree = await manager.create("identity", repo)
            git(repo, "worktree", "remove", str(tree.path))
            git(repo, "worktree", "add", str(tree.path), tree.branch)
            with pytest.raises(WorktreeError, match="身份"):
                await manager.acquire(tree.name)
            with pytest.raises(WorktreeError, match="身份"):
                await manager.remove(tree.name, discard=True)
            assert tree.path.exists()
        finally:
            await manager.close()

    asyncio.run(run())


def test_after_removal_ledger_failure_reports_physical_result(repo, monkeypatch):
    async def run():
        manager = await Manager.open(repo)
        try:
            tree = await manager.create("agent-a0000001", repo, manual=False)
            original = manager._save

            def save():
                if not tree.path.exists():
                    raise WorktreeError("fixture: ledger unavailable after deletion")
                original()

            monkeypatch.setattr(manager, "_save", save)
            report = await manager.cleanup(tree)
            assert report.directory_removed and report.branch_removed
            assert "ledger unavailable" in report.reason
            assert not tree.path.exists() and not git(
                repo, "branch", "--list", tree.branch
            )
            assert manager.find(tree.name).incomplete
        finally:
            await manager.close()

    asyncio.run(run())


def test_failed_git_removal_preserves_prepared_files(repo):
    async def run():
        settings = repo / ".zhisway" / "settings.local.yaml"
        settings.parent.mkdir()
        settings.write_text("permissions: {}\n")
        manager = await Manager.open(repo)
        try:
            tree = await manager.create("locked", repo)
            prepared = tree.path / ".zhisway" / "settings.local.yaml"
            assert prepared.exists()
            git(repo, "worktree", "lock", str(tree.path))
            with pytest.raises(WorktreeError):
                await manager.remove(tree.name)
            assert prepared.read_text() == "permissions: {}\n"
        finally:
            await manager.close()

    asyncio.run(run())


def test_same_content_write_does_not_make_clean_tree_dirty(repo):
    from zhisway.compact.state import SessionContext
    from zhisway.tool.file_history import FileHistory

    async def run():
        manager = await Manager.open(repo)
        try:
            tree = await manager.create("agent-a0000004", repo, manual=False)
            archive = SessionContext.create(repo).in_checkout(tree.path, tree.id)
            path = tree.path / "server.py"
            data = path.read_bytes()
            history = FileHistory(archive, tracked=False)
            history.track_write(path, data, lambda: path.write_bytes(data))
            assert (await manager.cleanup(tree)).removed
        finally:
            await manager.close()

    asyncio.run(run())


def test_git_failure_and_unique_base_block_cleanup(repo, monkeypatch):
    from zhisway.worktree import manager as module

    async def run():
        old = git(repo, "rev-parse", "HEAD")
        git(repo, "commit", "--allow-empty", "-m", "unique")
        manager = await Manager.open(repo)
        try:
            tree = await manager.create("alice", repo)
            with pytest.raises(WorktreeError, match="另一"):
                await Manager.open(repo)
            original = module.git

            async def status_fails(cwd, *args):
                if args[0] == "status":
                    raise WorktreeError("synthetic git status failure")
                return await original(cwd, *args)

            with monkeypatch.context() as patch:
                patch.setattr(module, "git", status_fails)
                with pytest.raises(WorktreeError, match="status failure"):
                    await manager.remove(tree.name)
            git(repo, "update-ref", "refs/heads/main", old, tree.base_commit)
            with pytest.raises(WorktreeError, match="基准"):
                await manager.remove(tree.name)
            assert tree.path.exists()
            assert git(repo, "rev-parse", tree.branch) == tree.base_commit
        finally:
            await manager.close()

    asyncio.run(run())


def test_ref_failure_reports_partial_removal(repo, monkeypatch):
    from zhisway.worktree import manager as module

    async def run():
        manager = await Manager.open(repo)
        try:
            tree = await manager.create("alice", repo)
            original = module.git

            async def refuse_ref(cwd, *args):
                if args[0] == "update-ref":
                    raise WorktreeError("synthetic ref update failure")
                return await original(cwd, *args)

            monkeypatch.setattr(module, "git", refuse_ref)
            result = await manager.remove(tree.name)
            assert result.directory_removed and not result.branch_removed
            assert "ref update failure" in result.reason
            assert manager.find(tree.name).incomplete
            assert git(repo, "rev-parse", tree.branch) == tree.base_commit
        finally:
            await manager.close()

    asyncio.run(run())
