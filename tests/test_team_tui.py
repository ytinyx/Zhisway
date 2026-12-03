import asyncio
import json
from pathlib import Path

from test_hook_tui import wait_idle
from test_subagent_catalog import put as put_role
from test_subagent_runner import Scripted
from test_subagent_tui import make_app
from test_worktree_manager import repo as worktree_repo  # noqa: F401

from zhisway.llm import StreamEvent, ToolCall
from zhisway.session.load import load_session


def answers(text):
    return StreamEvent(text=text, done=True, finish_reason="stop")


def tool(uid, tool_name, **args):
    return StreamEvent(
        tool_calls=[ToolCall(uid, tool_name, json.dumps(args))],
        done=True,
        finish_reason="tool_calls",
    )


def test_lead_is_woken_for_plan_and_member_resumes_same_checkout(request, monkeypatch):
    repo = request.getfixturevalue("worktree_repo")
    put_role(repo, "planner", "tools: [write_file]\nplan_mode_required: true\n")
    settings = repo / ".zhisway" / "settings.local.yaml"
    settings.write_text(
        "permissions:\n  allow: ['Write(delivery.txt)']\n", encoding="utf-8"
    )

    async def run():
        child_waiting = asyncio.Event()
        release = asyncio.Event()
        wrote = asyncio.Event()
        history = []
        auto = []

        class Provider(Scripted):
            async def stream(self, request):
                request.mark_dispatched()
                last = request.messages[-1]
                if request.purpose == "subagent":
                    if "start plan" in request.reminder:
                        child_waiting.set()
                        await release.wait()
                        assert "write_file" not in {item.name for item in request.tools}
                        yield tool(
                            "draft",
                            "team_send_message",
                            to="lead",
                            type="plan_request",
                            message="team plan",
                        )
                    elif "plan_response" in request.reminder:
                        history.extend(request.messages)
                        assert "write_file" in {item.name for item in request.tools}
                        yield tool(
                            "write",
                            "write_file",
                            path="delivery.txt",
                            content="authorized",
                        )
                    else:
                        if (
                            last.tool_results
                            and last.tool_results[0].tool_call_id == "write"
                        ):
                            assert not last.tool_results[0].is_error
                            wrote.set()
                        yield answers("member ready")
                elif last.content == "launch":
                    yield tool("new-team", "team_create", name="demo")
                elif (
                    last.tool_results
                    and last.tool_results[0].tool_call_id == "new-team"
                ):
                    yield tool(
                        "new-member",
                        "agent",
                        team_name="demo",
                        name="alice",
                        subagent_type="planner",
                        description="plan",
                        prompt="start plan",
                    )
                elif last.tool_results:
                    yield answers("lead idle")
                elif "plan_request" in request.reminder:
                    auto.append(request)
                    row = next(
                        json.loads(line)
                        for line in request.reminder.splitlines()
                        if line.startswith("{") and '"type": "plan_request"' in line
                    )
                    yield tool(
                        "approval",
                        "team_send_message",
                        to="alice",
                        type="plan_approval_response",
                        request_id=row["payload"]["request_id"],
                        approve=True,
                    )
                else:
                    yield answers("team update")

        app = make_app(repo, monkeypatch, Provider())
        async with app.run_test(size=(120, 32)):
            await app.submit("launch")
            await asyncio.wait_for(child_waiting.wait(), 12)
            await wait_idle(app)
            manager = app._teams.manager
            member = manager.team.members["alice"]
            old_id = member.id, member.session_id, member.tree_id
            release.set()
            await asyncio.wait_for(wrote.wait(), 12)
            await wait_idle(app)
            assert len(auto) == 1
            assert (member.id, member.session_id, member.tree_id) == old_id
            assert (Path(member.path) / "delivery.txt").read_text() == "authorized"
            assert not (repo / "delivery.txt").exists()
            assert any(
                any(call.id == "draft" for call in message.tool_calls)
                for message in history
            )
            loaded = load_session(app._session)
            assert len(loaded.successful_turns) == 1

    asyncio.run(run())


def test_user_takes_team_reservation_before_dispatch(request, monkeypatch):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        entered = asyncio.Event()
        complete = asyncio.Event()
        requests = []

        class Provider(Scripted):
            async def stream(self, request):
                text = request.messages[-1].content
                requests.append((text, request.reminder))
                if text.startswith("团队更新"):
                    entered.set()
                    await asyncio.Future()
                request.mark_dispatched()
                if text == "user goes first":
                    complete.set()
                yield answers("ready")

        app = make_app(repo, monkeypatch, Provider())
        async with app.run_test(size=(120, 32)):
            await app.submit("init")
            await wait_idle(app)
            manager = app._teams.manager
            team = await manager.create(app._session, "demo")
            member = await manager.add(team, "alice", "general-purpose")
            receipt = manager.send(team, member.id, "lead", "note", "mail for lead")
            await asyncio.wait_for(entered.wait(), 4)
            assert manager.mailbox(team).unread("lead")[0].id == receipt["id"]
            await app.submit("user goes first")
            await asyncio.wait_for(complete.wait(), 4)
            await wait_idle(app)
            assert sum(text.startswith("团队更新") for text, _ in requests) == 1
            assert "mail for lead" in requests[-1][1]
            assert not manager.mailbox(team).unread("lead")
            assert len(load_session(app._session).successful_turns) == 2

    asyncio.run(run())
