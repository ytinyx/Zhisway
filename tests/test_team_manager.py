import asyncio
from pathlib import Path

import pytest
from test_worktree_manager import git
from test_worktree_manager import repo as worktree_repo  # noqa: F401

from zhisway.compact.state import SessionContext
from zhisway.teams.manager import TeamManager
from zhisway.teams.models import TeamError
from zhisway.worktree.manager import Manager
from zhisway.worktree.models import WorktreeError


def test_member_identity_resume_and_dirty_cleanup(request):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        worktrees = await Manager.open(repo)
        manager = TeamManager(worktrees)
        lead = SessionContext.create(repo)
        team = await manager.create(lead, "demo")
        member = await manager.add(team, "writer", "general-purpose")
        root = Path(member.path)
        previous = member.id, member.session_id, member.tree_id
        with pytest.raises(WorktreeError):
            await worktrees.acquire(member.tree_name)
        (root / "only-here.txt").write_text("fixture", encoding="utf-8")
        await manager.pause(team)
        assert not worktrees.busy(member.tree_name)
        again = await manager.attach(lead, team.slug)
        resumed = again.members["writer"]
        assert (resumed.id, resumed.session_id, resumed.tree_id) == previous
        results = await manager.close(again, force=True)
        assert resumed.name in results and root.is_dir()
        assert again.status == "cleanup_pending"
        assert worktrees.find(member.tree_name).team_owner == ""
        assert not (repo / "only-here.txt").exists()
        await worktrees.close()

    asyncio.run(run())


def test_plan_version_and_role_scope(request):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        worktrees = await Manager.open(repo)
        manager = TeamManager(worktrees)
        lead = SessionContext.create(repo)
        team = await manager.create(lead, "plans")
        member = await manager.add(
            team, "planner", "general-purpose", plan_required=True
        )
        first = manager.submit_plan(team, member.id, "version one")
        with pytest.raises(TeamError):
            manager.decide_plan(team, member.id, member.name, first, True)
        manager.decide_plan(team, "lead", member.name, first, False, "revise")
        second = manager.submit_plan(team, member.id, "version two")
        assert second != first
        await manager.pause(team)
        await worktrees.close()
        worktrees = await Manager.open(repo)
        manager = TeamManager(worktrees)
        with pytest.raises(TeamError):
            await manager.attach(SessionContext.create(repo), team.slug)
        team = await manager.attach(lead, team.slug)
        member = manager.resolve(team, member.id)
        assert member.plan["id"] == second and member.plan["state"] == "pending"
        with pytest.raises(TeamError):
            manager.decide_plan(team, "lead", member.id, first, True)
        manager.decide_plan(team, "lead", member.id, second, True)
        assert member.plan["state"] == "approved"
        with pytest.raises(TeamError):
            manager.decide_plan(team, "lead", member.id, second, False)
        await manager.close(team, force=True)
        assert not git(repo, "branch", "--list", member.branch)
        await worktrees.close()

    asyncio.run(run())


def test_broadcast_retry_is_scoped_and_reuses_delivery_id(request, monkeypatch):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        from zhisway.teams.mailbox import Mailbox

        worktrees = await Manager.open(repo)
        manager = TeamManager(worktrees)
        lead = SessionContext.create(repo)
        other = manager.store.create("other", lead.session_id, repo, "refs/heads/main")
        team = await manager.create(lead, "messages")
        alice = await manager.add(team, "alice", "general-purpose")
        bob = await manager.add(team, "bob", "general-purpose")
        peer = await manager.add(team, "peer", "general-purpose")
        original = Mailbox.send

        def flaky(box, sender, recipient, *args, **kwargs):
            if recipient == bob.id:
                raise TeamError("mailbox contention")
            return original(box, sender, recipient, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Mailbox, "send", flaky)
            receipt = manager.send(team, alice.id, "*", "update", "hello")
            assert set(receipt["delivered_to"]) == {"lead", peer.id}
            assert receipt["failed"] == [
                {"recipient": bob.id, "error": "mailbox contention"}
            ]
        uid = receipt["id"]
        with pytest.raises(TeamError):
            manager.retry(team, peer.id, uid)
        with pytest.raises(TeamError):
            manager.retry(other, "lead", uid)
        assert manager.retry(team, alice.id, uid)["delivered_to"] == [bob.id]
        box = manager.mailbox(team)
        assert all(
            [item.id for item in box.unread(target)] == [uid]
            for target in ("lead", bob.id, peer.id)
        )
        assert not (box.directory / f"{alice.id}.json").exists()
        assert not manager.mailbox(other).unread("lead")
        await manager.close(team, force=True)
        await worktrees.close()

    asyncio.run(run())


def test_close_waits_and_retries_partial_git_cleanup(request, monkeypatch):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        worktrees = await Manager.open(repo)
        manager = TeamManager(worktrees)
        lead = SessionContext.create(repo)
        team = await manager.create(lead, "cleanup")
        member = await manager.add(team, "alice", "general-purpose")
        checkout = Path(member.path)
        archive = manager.context(team, member).session_dir
        entered = asyncio.Event()
        stopped = asyncio.Event()

        async def runner(_team, _member):
            try:
                entered.set()
                await asyncio.Future()
            finally:
                await asyncio.sleep(0.02)
                stopped.set()

        manager.runner = runner
        manager.send(team, "lead", member.id, "start", "start")
        await asyncio.wait_for(entered.wait(), 2)
        with pytest.raises(TeamError, match="运行中"):
            await manager.close(team, force=False)
        assert (
            checkout.is_dir() and archive.is_dir() and worktrees.busy(member.tree_name)
        )
        original = worktrees._save

        def fail_forget():
            if not worktrees.list():
                raise WorktreeError("simulated ledger write failure")
            original()

        with monkeypatch.context() as patch:
            patch.setattr(worktrees, "_save", fail_forget)
            assert member.name in await manager.close(team, force=True)
        assert stopped.is_set()
        assert not checkout.exists()
        assert not git(repo, "branch", "--list", member.branch)
        assert archive.is_dir()
        await worktrees.close()
        worktrees = await Manager.open(repo)
        manager = TeamManager(worktrees)
        pending = manager.store.get(team.slug)
        assert pending.status == "cleanup_pending"
        assert not await manager.close(pending, force=False)
        assert not worktrees.list() and not archive.exists()
        assert lead.session_dir.is_dir()
        await worktrees.close()

    asyncio.run(run())


@pytest.mark.parametrize("dirty", [False, True])
def test_resume_cleanup_before_git_removed_the_checkout(request, dirty):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        worktrees = await Manager.open(repo)
        manager = TeamManager(worktrees)
        lead = SessionContext.create(repo)
        team = await manager.create(lead, "closing")
        member = await manager.add(team, "alice", "general-purpose")
        archive = manager.context(team, member).session_dir
        tree = worktrees.find(member.tree_name)
        team.status = "closing"
        manager.store.save(team)
        tree.incomplete = True
        tree.removal_tip = tree.base_commit
        worktrees._save()
        if dirty:
            (tree.path / "user.txt").write_text("keep", encoding="utf-8")
        await worktrees.close()

        worktrees = await Manager.open(repo)
        manager = TeamManager(worktrees)
        results = await manager.close(manager.store.get(team.slug), force=False)
        if dirty:
            assert member.name in results
            assert worktrees.find(member.tree_name).team_owner == ""
            assert (tree.path / "user.txt").read_text(encoding="utf-8") == "keep"
            assert archive.is_dir() and git(repo, "branch", "--list", member.branch)
        else:
            assert not results
            assert not tree.path.exists() and not archive.exists()
            assert not git(repo, "branch", "--list", member.branch)
        assert lead.session_dir.is_dir()
        await worktrees.close()

    asyncio.run(run())
