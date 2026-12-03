import asyncio
import json

from test_worktree_manager import repo as worktree_repo  # noqa: F401

from zhisway.agent import Agent
from zhisway.agent.runtime import SessionRuntime
from zhisway.compact.state import SessionContext
from zhisway.llm import ToolCall
from zhisway.permission import Decision, Mode
from zhisway.teams.context import TeamContext
from zhisway.teams.manager import TeamManager
from zhisway.tool import new_default_registry
from zhisway.worktree.manager import Manager


def test_team_control_plane_and_notice_snapshot(request):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        worktrees = await Manager.open(repo)
        manager = TeamManager(worktrees)
        runtime = SessionRuntime(SessionContext.create(repo), 128000)
        team = await manager.create(runtime.session, "demo")
        member = await manager.add(
            team, "planner", "general-purpose", plan_required=True
        )
        scope = TeamContext(manager, runtime, member=member)
        agent = Agent(None, new_default_registry(repo), runtime=runtime, team=scope)

        def make(kind):
            return ToolCall(
                "call",
                "team_send_message",
                json.dumps({"type": kind, "to": "lead", "message": "draft"}),
            )

        assert (
            agent._check_permission(Mode.PLAN, make("plan_request"))[0]
            is Decision.ALLOW
        )
        assert agent._check_permission(Mode.PLAN, make("text"))[0] is Decision.DENY
        assert "team_send_message" in {
            tool.name for tool in agent._definitions(Mode.PLAN)
        }
        manager.send(team, "lead", member.id, "probe", "read me")
        chosen = scope.snapshot(10000)
        assert "read me" in chosen.text and scope.snapshot(10000).ids == chosen.ids
        scope.confirm(chosen)
        assert not scope.snapshot(10000).ids
        await manager.close(team, force=True)
        await worktrees.close()

    asyncio.run(run())


def test_coordinator_filters_and_only_allows_approved_git(request):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        worktrees = await Manager.open(repo)
        runtime = SessionRuntime(SessionContext.create(repo), 128000)
        scope = TeamContext(TeamManager(worktrees), runtime, coordinator=True)
        agent = Agent(None, new_default_registry(repo), runtime=runtime, team=scope)
        write = ToolCall("1", "write_file", '{"path":"p","content":"x"}')
        generic = ToolCall("2", "bash", '{"command":"echo x > denied"}')
        integration = ToolCall(
            "3", "bash", '{"command":"git merge worktree-team-demo+writer"}'
        )
        assert agent._check_permission(Mode.DEFAULT, write)[0] is Decision.DENY
        assert agent._check_permission(Mode.DEFAULT, generic)[0] is Decision.DENY
        assert agent._check_permission(Mode.DEFAULT, integration)[0] is Decision.ASK
        assert agent._check_permission(Mode.PLAN, integration)[0] is Decision.DENY
        await worktrees.close()

    asyncio.run(run())
