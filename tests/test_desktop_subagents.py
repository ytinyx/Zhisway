import json

import pytest

pytest.importorskip("fastapi")
from desktop_support import configure, new_session, poll, register, submit
from fastapi.testclient import TestClient

from zhisway.desktop_api.app import create_app
from zhisway.llm import StreamEvent, ToolCall


def client():
    return TestClient(
        create_app("local-subagent-test"),
        headers={"Authorization": "Bearer local-subagent-test"},
    )


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


def workspace(root):
    project = root / "project"
    configure(project)
    return project


class SubagentProvider:
    name = model = "fixture"

    def __init__(self, *, write=False):
        self.requests = []
        self.write = write

    async def aclose(self):
        pass

    async def stream(self, request):
        self.requests.append(request)
        if request.purpose != "subagent":
            yield StreamEvent(text="主会话已收到结果", done=True, finish_reason="stop")
            return

        results = request.messages[-1].tool_results
        if self.write and not results:
            yield StreamEvent(
                tool_calls=[
                    ToolCall(
                        "fixture-child-write",
                        "write_file",
                        json.dumps({"path": "child.txt", "content": "child wrote"}),
                    )
                ],
                done=True,
                finish_reason="tool_calls",
            )
            return
        yield StreamEvent(text="独立子任务的结果", done=True, finish_reason="stop")


def use_provider(monkeypatch, provider):
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda *args, **kwargs: provider
    )


def finished(http, run):
    return poll(http, run, lambda current: current["status"] == "finished")


def read_events(http, run):
    response = http.get(run + "/events")
    response.raise_for_status()
    return [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


def test_desktop_lists_roles_and_dispatches_a_readonly_child_without_model_selection(
    tmp_path, monkeypatch
):
    project = workspace(tmp_path)
    provider = SubagentProvider(write=True)
    use_provider(monkeypatch, provider)
    task_text = "读取实现并列出文件入口"

    with client() as http:
        sessions = register(http, project)
        endpoint = sessions.removesuffix("/sessions") + "/subagents"
        response = http.get(endpoint)
        response.raise_for_status()
        roles = {role["name"]: role for role in response.json()}
        assert {"explore", "plan", "general-purpose"} <= roles.keys()
        assert roles["explore"]["source"] == "builtin"
        assert roles["explore"]["description"]

        session = new_session(http, sessions)
        run = submit(http, session, task_text, subagent_type="explore")
        snapshot = finished(http, run)
        assert snapshot["outcome"] == "success"
        child = snapshot["subagent"]
        assert child["name"] == "explore"
        assert child["status"] == "completed" and child["result"] == "独立子任务的结果"
        assert not snapshot["pending"] and not (project / "child.txt").exists()

        request = provider.requests[0]
        assert request.purpose == "subagent"
        assert any(task_text in message.content for message in request.messages)
        tools = {tool.name for tool in request.tools}
        assert "read_file" in tools
        assert {"write_file", "edit_file", "bash"}.isdisjoint(tools)
        assert provider.requests[1].messages[-1].tool_results[0].is_error

        events = [
            event["task"]
            for event in read_events(http, run)
            if event["type"] == "subagent.state"
        ]
        assert events[0]["status"] == "running"
        assert events[-1]["status"] == "completed"
        assert {event["id"] for event in events} == {child["id"]}

        assert submit(http, session, task_text, subagent_type="explore") == run
        conflict = http.post(
            session + "/runs",
            json={
                "text": task_text,
                "model_id": 0,
                "request_id": "key",
                "subagent_type": "plan",
            },
        )
        assert (
            conflict.status_code == 409
            and conflict.json()["code"] == "request_conflict"
        )

    with client() as restarted:
        base = register(restarted, project)
        saved = restarted.get(base + "/" + session.rsplit("/", 1)[-1])
        saved.raise_for_status()
        assert "独立子任务的结果" in json.dumps(
            saved.json()["history"], ensure_ascii=False
        )


@pytest.mark.parametrize("fork_context", [False, True])
def test_desktop_child_copies_existing_history_only_when_requested(
    tmp_path, monkeypatch, fork_context
):
    project = workspace(tmp_path)
    provider = SubagentProvider(write=True)
    use_provider(monkeypatch, provider)
    anchor = "主对话已经确认项目代号为青禾。"
    task = "核对当前工作区。"
    options = {"fork_context": True} if fork_context else {}

    with client() as http:
        session = new_session(http, register(http, project))
        assert (
            finished(http, submit(http, session, anchor, "parent"))["outcome"]
            == "success"
        )
        run = submit(http, session, task, "child", subagent_type="explore", **options)
        assert finished(http, run)["outcome"] == "success"
        assert (
            submit(http, session, task, "child", subagent_type="explore", **options)
            == run
        )
        conflict = http.post(
            session + "/runs",
            json={
                "request_id": "child",
                "model_id": 0,
                "text": task,
                "subagent_type": "explore",
                "fork_context": not fork_context,
            },
        )
        assert conflict.status_code == 409

        parent, child, child_after_tool = provider.requests
        assert [request.purpose for request in provider.requests] == [
            "chat",
            "subagent",
            "subagent",
        ]
        assert child.messages[-1].content.endswith(task)
        assert [(message.role, message.content) for message in child.messages[:-1]] == (
            [("user", anchor), ("assistant", "主会话已收到结果")]
            if fork_context
            else []
        )
        assert [message.content for message in parent.messages] == [anchor]
        tools = {tool.name for tool in child.tools}
        assert {"read_file", "glob", "grep"} <= tools
        assert {"write_file", "edit_file", "bash", "agent"}.isdisjoint(tools)
        (child_result,) = child_after_tool.messages[-1].tool_results
        assert (
            child_result.tool_call_id == "fixture-child-write" and child_result.is_error
        )

        assert (
            finished(http, submit(http, session, "继续主对话。", "later"))["outcome"]
            == "success"
        )
        main_history = provider.requests[-1].messages
        assert any(message.content == "独立子任务的结果" for message in main_history)
        assert not any(
            call.id == "fixture-child-write"
            for message in main_history
            for call in message.tool_calls
        )
        assert not (project / "child.txt").exists()


def test_desktop_fork_request_needs_a_boolean_and_a_role(tmp_path, monkeypatch):
    project = workspace(tmp_path)
    provider = SubagentProvider()
    use_provider(monkeypatch, provider)
    with client() as http:
        session = new_session(http, register(http, project))
        for options in (
            {"fork_context": True},
            {"subagent_type": "explore", "fork_context": "true"},
        ):
            response = http.post(
                session + "/runs",
                json={
                    "request_id": "invalid",
                    "text": "检查",
                    "model_id": 0,
                    **options,
                },
            )
            assert response.status_code == 422
        assert not provider.requests


@pytest.mark.parametrize("decision", ["allow", "deny", "stop"])
def test_desktop_subagent_waits_for_permission_and_can_be_stopped(
    tmp_path, monkeypatch, decision
):
    project = workspace(tmp_path)
    provider = SubagentProvider(write=True)
    use_provider(monkeypatch, provider)
    path = project / "child.txt"
    with client() as http:
        session = new_session(http, register(http, project))
        run = submit(http, session, "生成一个文件", subagent_type="general-purpose")
        snapshot = poll(
            http,
            run,
            lambda state: bool(state["pending"]) or state["status"] == "finished",
        )
        (approval,) = snapshot["pending"]
        assert approval["name"] == "write_file"
        assert approval["task_id"] == snapshot["subagent"]["id"]
        assert not path.exists()
        decision_url = run + "/approvals/" + approval["id"]

        if decision == "stop":
            assert http.post(run + "/stop").status_code == 200
            final = finished(http, run)
            assert final["outcome"] == "cancelled"
            assert final["subagent"]["status"] == "cancelled"
            assert (
                http.post(decision_url, json={"decision": "allow"}).status_code == 409
            )
        else:
            assert (
                http.post(decision_url, json={"decision": decision}).status_code == 200
            )
            final = finished(http, run)
            assert final["outcome"] == "success"
            assert final["subagent"]["status"] == "completed"
        assert not final["pending"]
        assert path.exists() is (decision == "allow")
        if decision == "allow":
            assert path.read_text() == "child wrote"
            assert [item["path"] for item in final["changes"]] == ["child.txt"]
        else:
            assert not final["changes"]


@pytest.mark.parametrize(
    ("fork_context", "decision"), [(False, "allow"), (True, "allow"), (True, "deny")]
)
def test_cross_provider_subagent_discloses_the_endpoint_before_dispatch(
    tmp_path, monkeypatch, fork_context, decision
):
    project = workspace(tmp_path)
    (project / ".zhisway/config.yaml").write_text(
        """providers:
  - name: fixture
    model: fixture
    protocol: openai
    api_key: parent-fixture-placeholder
    base_url: http://127.0.0.1:26661/v1
  - name: worker
    model: worker
    protocol: openai
    api_key: child-fixture-placeholder
    base_url: http://127.0.0.1:26662/v1
""",
        encoding="utf-8",
    )
    roles = project / ".zhisway/agents"
    roles.mkdir()
    (roles / "external.md").write_text(
        "---\nname: external\ndescription: 外部角色\nmodel: worker\n---\n独立核对指定内容。\n",
        encoding="utf-8",
    )
    parent, worker = SubagentProvider(), SubagentProvider()

    def open_provider(config, **_):
        return worker if config.model == "worker" else parent

    monkeypatch.setattr("zhisway.application.session.new_provider", open_provider)
    monkeypatch.setattr(
        "zhisway.desktop_api.turn_connectors.new_provider", open_provider
    )

    with client() as http:
        session = new_session(http, register(http, project))
        anchor = "这是派发前的主对话内容。"
        assert (
            finished(http, submit(http, session, anchor, "parent"))["outcome"]
            == "success"
        )
        run = submit(
            http,
            session,
            "核对这个任务",
            subagent_type="external",
            fork_context=fork_context,
        )
        pending = poll(
            http,
            run,
            lambda current: bool(current["pending"]) or current["status"] == "finished",
        )
        (approval,) = pending["pending"]
        assert approval["name"] == "agent"
        assert "http://127.0.0.1:26662/v1" in approval["disclosure"]
        assert ("主对话快照" in approval["disclosure"]) is fork_context
        assert anchor not in json.dumps(approval, ensure_ascii=False)
        assert not approval["allow_rule"] and not worker.requests
        assert "fixture-placeholder" not in json.dumps(approval, ensure_ascii=False)

        action = run + "/approvals/" + approval["id"]
        assert http.post(action, json={"decision": "always"}).status_code == 400
        assert http.post(action, json={"decision": decision}).status_code == 200
        final = finished(http, run)
        if decision == "deny":
            assert final["outcome"] == "error"
            assert not worker.requests
            return
        assert final["subagent"]["status"] == "completed"
        assert [request.purpose for request in worker.requests] == ["subagent"]
        assert (
            any(message.content == anchor for message in worker.requests[0].messages)
            is fork_context
        )
