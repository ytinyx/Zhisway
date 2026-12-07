import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from desktop_support import configure, new_session, poll, register, submit
from fastapi.testclient import TestClient
from test_worktree_manager import git
from test_worktree_manager import repo as worktree_repo  # noqa: F401

from zhisway.desktop_api.app import create_app
from zhisway.llm import StreamEvent, ToolCall


class TeamProvider:
    name = model = "fixture"

    def __init__(self):
        self.requests = []

    async def aclose(self):
        pass

    async def stream(self, request):
        self.requests.append(request)
        request.mark_dispatched()
        if request.purpose != "subagent":
            question = next(
                (
                    message.content
                    for message in reversed(request.messages)
                    if message.role == "user"
                ),
                "",
            )
            actions = {
                "让 Lead 登记任务": (
                    "team_task_create",
                    {"title": "从 Lead 登记的任务"},
                ),
                "让 Lead 派出第二位队员": (
                    "agent",
                    {
                        "team_name": "desktop-demo",
                        "name": "lead-reader",
                        "subagent_type": "explore",
                        "description": "模型派发",
                        "prompt": "核对 Lead 派发的任务",
                    },
                ),
            }
            if (
                request.purpose == "chat"
                and question in actions
                and not request.messages[-1].tool_results
            ):
                name, args = actions[question]
                yield StreamEvent(
                    tool_calls=[
                        ToolCall(
                            f"lead-call-{len(self.requests)}", name, json.dumps(args)
                        )
                    ],
                    done=True,
                    finish_reason="tool_calls",
                )
                return
            yield StreamEvent(text="Lead 会话已建立。", done=True, finish_reason="stop")
            return
        reminder = request.reminder
        if "先提交实施计划" in reminder:
            name = "team_send_message"
            args = {
                "to": "lead",
                "type": "plan_request",
                "message": "先写测试，再生成文件。",
            }
        elif '"type": "plan_response"' in reminder and '"approve": true' in reminder:
            name = "write_file"
            args = {"path": "team-output.txt", "content": "队员已落盘"}
        else:
            text = (
                "队员收到续派指令。" if "补查第二项" in reminder else "队员已完成本轮。"
            )
            yield StreamEvent(text=text, done=True, finish_reason="stop")
            return

        yield StreamEvent(
            tool_calls=[
                ToolCall(f"team-call-{len(self.requests)}", name, json.dumps(args))
            ],
            done=True,
            finish_reason="tool_calls",
        )


@pytest.fixture()
def team_project(request, monkeypatch):
    project = request.getfixturevalue("worktree_repo")
    home = project / ".zhisway" / "isolated-profile"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    configure(project)
    provider = TeamProvider()

    def open_fixture(*args, **kwargs):
        return provider

    monkeypatch.setattr("zhisway.application.session.new_provider", open_fixture)
    monkeypatch.setattr("zhisway.desktop_api.team_host.new_provider", open_fixture)
    return project, provider


def client():
    return TestClient(
        create_app("team-test"), headers={"Authorization": "Bearer team-test"}
    )


def lead(http, sessions, label="lead"):
    session = new_session(http, sessions, label)
    run = submit(http, session, "建立团队测试会话")
    assert (
        poll(http, run, lambda state: state["status"] == "finished")["outcome"]
        == "success"
    )
    return session


def action(http, endpoint, kind, **fields):
    if kind in {"create", "resume"}:
        workspace = http.get(endpoint.split("/sessions/", 1)[0])
        workspace.raise_for_status()
        fields.setdefault("model_key", workspace.json()["models"][0]["key"])
    response = http.post(endpoint, json={"action": kind, **fields})
    assert response.is_success, response.text
    return response.json()


def member_in(snapshot, name):
    return next((item for item in snapshot["members"] if item["name"] == name), {})


def has_message(snapshot, text):
    return any(text in item["content"] for item in snapshot["messages"])


def test_desktop_team_endpoint_requires_local_authentication():
    with TestClient(create_app("team-test")) as http:
        endpoint = "/v1/workspaces/fixture/sessions/fixture/team"
        assert http.get(endpoint).status_code == 401
        assert http.post(endpoint, json={"action": "pause"}).status_code == 401


def test_desktop_team_uses_shared_tasks_and_keeps_identity_across_pause_and_restart(
    team_project,
):
    project, provider = team_project
    with client() as http:
        sessions = register(http, project)
        other = lead(http, sessions, "other") + "/team"
        session = lead(http, sessions)
        endpoint = session + "/team"
        assert http.get(endpoint).json()["team"] is None
        action(http, endpoint, "create", name="desktop-demo")
        team = http.get(endpoint).json()["team"]
        assert team["slug"] == "desktop-demo" and team["backend"] == "in-process"
        for response in (
            http.patch(session, json={"archived": True}),
            http.delete(session),
        ):
            assert (
                response.status_code == 409 and response.json()["code"] == "team_owner"
            )

        assert http.get(other).json()["teams"] == []
        denied = http.post(other, json={"action": "resume", "name": team["slug"]})
        assert 400 <= denied.status_code < 500

        action(
            http,
            endpoint,
            "task_create",
            subject="阅读已有接口",
            description="记录入口",
        )
        task = http.get(endpoint).json()["tasks"][0]
        assert task["title"] == "阅读已有接口" and task["status"] == "pending"

        action(
            http,
            endpoint,
            "dispatch",
            name="reader",
            role="explore",
            prompt="核对第一个入口",
            plan_required=False,
        )
        state = poll(
            http,
            endpoint,
            lambda snapshot: (
                member_in(snapshot, "reader").get("status") == "idle"
                and has_message(snapshot, "队员已完成本轮。")
            ),
        )
        member = member_in(state, "reader")
        checkout = Path(member["path"])
        assert checkout != project and checkout.joinpath("server.py").exists()
        assert git(checkout, "branch", "--show-current") == member["branch"]
        worker_requests = [
            item for item in provider.requests if item.purpose == "subagent"
        ]
        assert any("核对第一个入口" in item.reminder for item in worker_requests)
        assert not any(tool.name == "write_file" for tool in worker_requests[0].tools)

        from_chat = len(provider.requests)
        run = submit(http, session, "让 Lead 登记任务", ident="create-from-chat")
        assert (
            poll(http, run, lambda state: state["status"] == "finished")["outcome"]
            == "success"
        )
        assert any(
            item["title"] == "从 Lead 登记的任务"
            for item in http.get(endpoint).json()["tasks"]
        )
        lead_request = next(
            item for item in provider.requests[from_chat:] if item.purpose == "chat"
        )
        tools = {tool.name: tool for tool in lead_request.tools}
        assert {"team_task_list", "team_send_message", "agent"} <= tools.keys()
        fields = tools["agent"].input_schema["properties"]
        assert {"team_name", "name"} <= fields.keys()
        assert "run_in_background" not in fields
        assert (
            "member_result" in lead_request.reminder
            and "队员已完成本轮。" in lead_request.reminder
        )
        assert has_message(http.get(endpoint).json(), "队员已完成本轮。")

        run = submit(
            http, session, "让 Lead 派出第二位队员", ident="dispatch-from-chat"
        )
        assert (
            poll(http, run, lambda state: state["status"] == "finished")["outcome"]
            == "success"
        )
        poll(
            http,
            endpoint,
            lambda snapshot: (
                member_in(snapshot, "lead-reader").get("status") == "idle"
                and any(
                    "核对 Lead 派发的任务" in item.reminder
                    for item in provider.requests
                )
            ),
        )

        action(
            http,
            endpoint,
            "task_update",
            task_id=task["id"],
            owner="reader",
            status="completed",
        )
        task_now = http.get(endpoint).json()["tasks"][0]
        assert task_now["assignee"] == "reader" and task_now["status"] == "completed"
        action(http, endpoint, "message", to=member["id"], message="补查第二项")
        poll(
            http, endpoint, lambda snapshot: has_message(snapshot, "队员收到续派指令。")
        )

        action(http, endpoint, "pause")
        paused = http.get(endpoint).json()
        assert paused["team"] is None and paused["teams"][0]["status"] == "paused"
        assert http.delete(session).status_code == 409
        assert checkout.exists()

    with client() as restarted:
        sessions = register(restarted, project)
        endpoint = sessions + "/" + session.rsplit("/", 1)[-1] + "/team"
        saved = restarted.get(endpoint).json()
        assert saved["team"] is None and saved["teams"][0]["id"] == team["id"]
        action(restarted, endpoint, "resume", name="desktop-demo")
        restored = restarted.get(endpoint).json()
        again = member_in(restored, "reader")
        assert (again["id"], again["path"], again["branch"]) == (
            member["id"],
            member["path"],
            member["branch"],
        )
        assert restored["tasks"][0]["status"] == "completed"
        action(restarted, endpoint, "close", force=False)
        assert restarted.get(endpoint).json()["teams"] == []
        assert not checkout.exists()
        assert not git(project, "branch", "--list", member["branch"])


def test_desktop_team_plan_and_write_require_separate_approvals(team_project):
    project, provider = team_project
    with client() as http:
        endpoint = lead(http, register(http, project)) + "/team"
        action(http, endpoint, "create", name="plan-demo")
        action(
            http,
            endpoint,
            "dispatch",
            name="writer",
            role="general-purpose",
            prompt="先提交实施计划",
            plan_required=True,
        )

        waiting = poll(
            http,
            endpoint,
            lambda snapshot: (
                member_in(snapshot, "writer").get("status") == "waiting_plan"
            ),
        )
        member = member_in(waiting, "writer")
        plan = member["plan"]
        assert plan["state"] == "pending" and "先写测试" in plan["text"]
        assert any(item["kind"] == "plan_request" for item in waiting["messages"])
        assert not waiting["approvals"]
        member_requests = [
            item for item in provider.requests if item.purpose == "subagent"
        ]
        assert not any(
            tool.name == "write_file" for item in member_requests for tool in item.tools
        )

        invalid = http.post(
            endpoint,
            json={
                "action": "plan_decide",
                "member": member["id"],
                "request_id": "0" * 32,
                "approved": True,
            },
        )
        assert 400 <= invalid.status_code < 500
        action(
            http,
            endpoint,
            "plan_decide",
            member=member["id"],
            request_id=plan["id"],
            approved=True,
        )
        pending = poll(http, endpoint, lambda snapshot: bool(snapshot["approvals"]))
        (approval,) = pending["approvals"]
        assert approval["name"] == "write_file"
        assert approval["member"] in {member["id"], member["name"]}
        wake = http.post(endpoint + "/wake", json={"model_id": 0, "allow_start": False})
        assert wake.status_code == 200
        assert wake.json() == {"session": None, "approvals": 1}
        assert member_in(pending, "writer")["plan"]["state"] == "approved"
        target = Path(member["path"]) / "team-output.txt"
        assert not target.exists()

        action(http, endpoint, "approval", id=approval["id"], decision="allow")
        settled = poll(
            http,
            endpoint,
            lambda snapshot: (
                not snapshot["approvals"]
                and member_in(snapshot, "writer").get("status") == "idle"
            ),
        )
        assert has_message(settled, "队员已完成本轮。")
        assert target.read_text(encoding="utf-8") == "队员已落盘"
        assert not (project / target.name).exists()
        again = http.post(
            endpoint,
            json={"action": "approval", "id": approval["id"], "decision": "deny"},
        )
        assert 400 <= again.status_code < 500
        action(http, endpoint, "close", force=False)
        assert target.exists() and git(project, "branch", "--list", member["branch"])


def test_desktop_team_discloses_another_model_endpoint_before_dispatch(
    team_project, monkeypatch
):
    project, provider = team_project
    worker = TeamProvider()
    (project / ".zhisway/config.yaml").write_text(
        """providers:
  - name: fixture
    model: fixture
    protocol: openai
    api_key: lead-fixture-placeholder
    base_url: http://127.0.0.1:26661/v1
  - name: worker
    model: worker
    protocol: openai
    api_key: worker-fixture-placeholder
    base_url: http://127.0.0.1:26662/v1
""",
        encoding="utf-8",
    )
    agents = project / ".zhisway/agents"
    agents.mkdir()
    (agents / "remote-role.md").write_text(
        "---\nname: remote-role\ndescription: 核对项目\nmodel: worker\n---\n只读检查指定文件。\n",
        encoding="utf-8",
    )

    def open_provider(config, **kwargs):
        return worker if config.model == "worker" else provider

    monkeypatch.setattr("zhisway.desktop_api.team_host.new_provider", open_provider)
    with client() as http:
        endpoint = lead(http, register(http, project)) + "/team"
        action(http, endpoint, "create", name="endpoint-demo")
        requested = action(
            http,
            endpoint,
            "dispatch",
            name="reviewer",
            role="remote-role",
            prompt="核对工程入口",
        )
        assert not requested["members"] and not worker.requests
        (approval,) = requested["approvals"]
        assert (
            approval["name"] == "agent"
            and "http://127.0.0.1:26662/v1" in approval["disclosure"]
        )
        assert "fixture-placeholder" not in json.dumps(approval, ensure_ascii=False)

        action(http, endpoint, "approval", id=approval["id"], decision="allow")
        completed = poll(
            http, endpoint, lambda snapshot: has_message(snapshot, "队员已完成本轮。")
        )
        assert member_in(completed, "reviewer")["status"] == "idle"
        assert [request.purpose for request in worker.requests] == ["subagent"]
        assert "核对工程入口" in worker.requests[0].reminder
        assert not any(request.purpose == "subagent" for request in provider.requests)
