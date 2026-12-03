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
        team = await manager.create(SessionContext.create(repo), "plans")
        member = await manager.add(
            team, "planner", "general-purpose", plan_required=True
        )
        first = manager.submit_plan(team, member.id, "version one")
        with pytest.raises(TeamError):
            manager.decide_plan(team, member.id, member.name, first, True)
        manager.decide_plan(team, "lead", member.name, first, False, "revise")
        second = manager.submit_plan(team, member.id, "version two")
        assert second != first
        with pytest.raises(TeamError):
            manager.decide_plan(team, "lead", member.id, first, True)
        manager.decide_plan(team, "lead", member.id, second, True)
        assert member.plan["state"] == "approved"
        await manager.close(team, force=True)
        assert not git(repo, "branch", "--list", member.branch)
        await worktrees.close()

    asyncio.run(run())
