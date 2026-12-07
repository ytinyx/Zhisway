import asyncio
import json
from pathlib import Path
from threading import Event

import pytest

pytest.importorskip("fastapi")
from desktop_support import configure, new_session, poll, register, submit
from fastapi.testclient import TestClient
from test_worktree_manager import git
from test_worktree_manager import repo as worktree_repo  # noqa: F401

from zhisway.desktop_api.app import create_app
from zhisway.llm import StreamEvent, ToolCall

TEAM_PROMPT = "建个团队，拆出检查入口和测试覆盖这两项任务。"
CHILD_PROMPT = "请派一个子智能体草拟交付文件。"
FORK_PROMPT = "请带上前面的主对话，派一个子智能体来核对。"
REPORT = "已核对入口，找到两处调用。"


def model_call(call_id, tool, **args):
    return StreamEvent(
        tool_calls=[ToolCall(call_id, tool, json.dumps(args, ensure_ascii=False))],
        done=True,
        finish_reason="tool_calls",
    )


def reply(text):
    return StreamEvent(text=text, done=True, finish_reason="stop")


class DelegationModel:
    name = model = "fixture"

    def __init__(self):
        self.requests = []
        self.release_worker = Event()

    async def aclose(self):
        pass

    async def stream(self, request):
        self.requests.append(request)
        request.mark_dispatched()
        results = request.messages[-1].tool_results
        last_result = results[0].tool_call_id if results else ""
        names = {tool.name for tool in request.tools}
        if request.purpose == "subagent":
            if "核对入口" in request.reminder:
                if not await asyncio.to_thread(self.release_worker.wait, 15):
                    raise AssertionError("测试尚未放行队员报告。")
                yield reply(REPORT)
            elif not last_result and "write_file" in names:
                yield model_call(
                    "child-write", "write_file", path="deliverable.txt", content="草稿"
                )
            else:
                yield reply("已草拟交付文件。")
            return

        question = next(
            (
                message.content
                for message in reversed(request.messages)
                if message.role == "user"
            ),
            "",
        )
        if question == CHILD_PROMPT and not last_result:
            yield model_call(
                "delegate-child",
                "agent",
                subagent_type="general-purpose",
                description="草拟文件",
                prompt="生成交付草稿。",
            )
        elif question == FORK_PROMPT and not last_result:
            yield model_call(
                "delegate-fork",
                "agent",
                subagent_type="explore",
                description="核对主对话信息",
                prompt="核对项目代号。",
                fork_context=True,
            )
        elif REPORT in request.reminder:
            yield reply("Lead 已根据队员报告完成汇总。")
        elif question == TEAM_PROMPT and not last_result:
            yield model_call("create-team", "team_create", name="chat-team")
        elif (
            question == TEAM_PROMPT
            and last_result == "create-team"
            and not results[0].is_error
        ):
            yield model_call("add-task", "team_task_create", title="核对入口")
        elif (
            question == TEAM_PROMPT
            and last_result == "add-task"
            and not results[0].is_error
        ):
            yield model_call(
                "delegate-member",
                "agent",
                team_name="chat-team",
                name="reader",
                subagent_type="explore",
                description="核对入口",
                prompt="核对入口并向 Lead 汇报。",
            )
        else:
            yield reply("主对话本轮结束。")


@pytest.fixture()
def model_and_home(tmp_path, monkeypatch):
    home = tmp_path / "isolated-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    provider = DelegationModel()
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda *a, **kw: provider
    )
    monkeypatch.setattr(
        "zhisway.desktop_api.team_host.new_provider", lambda *a, **kw: provider
    )
    return provider


@pytest.fixture()
def git_project(request):
    project = request.getfixturevalue("worktree_repo")
    configure(project)
    return project


def client():
    return TestClient(
        create_app("desktop-auto-test"),
        headers={"Authorization": "Bearer desktop-auto-test"},
    )


def finished(http, run):
    return poll(http, run, lambda state: state["status"] == "finished")


def test_normal_chat_delegates_to_a_child_and_retains_write_approval(
    tmp_path, model_and_home
):
    project = tmp_path / "plain"
    configure(project)
    with client() as http:
        session = new_session(http, register(http, project))
        run = submit(http, session, CHILD_PROMPT)
        waiting = poll(
            http, run, lambda state: state["pending"] or state["status"] == "finished"
        )
        assert [request.purpose for request in model_and_home.requests[:2]] == [
            "chat",
            "subagent",
        ]
        assert "agent" in {tool.name for tool in model_and_home.requests[0].tools}
        (approval,) = waiting["pending"]
        assert (
            approval["name"] == "write_file"
            and approval["task_id"] == waiting["subagent"]["id"]
        )
        deliverable = project / "deliverable.txt"
        assert not deliverable.exists()
        decision = http.post(
            run + f"/approvals/{approval['id']}", json={"decision": "allow"}
        )
        assert decision.is_success, decision.text
        done = finished(http, run)
        assert (
            done["outcome"] == "success" and done["subagent"]["status"] == "completed"
        )
        assert deliverable.read_text(encoding="utf-8") == "草稿"
        assert not (project / ".zhisway" / "teams").exists()


def test_chat_delegation_can_fork_its_current_message_prefix(
    git_project, model_and_home
):
    anchor = "项目代号为青禾。"
    with client() as http:
        session = new_session(http, register(http, git_project))
        assert (
            finished(http, submit(http, session, anchor, "first"))["outcome"]
            == "success"
        )
        done = finished(http, submit(http, session, FORK_PROMPT, "fork"))
        assert (
            done["outcome"] == "success" and done["subagent"]["status"] == "completed"
        )

        _, parent, child, followup = model_and_home.requests
        tool = next(tool for tool in parent.tools if tool.name == "agent")
        assert tool.input_schema["properties"]["fork_context"]["type"] == "boolean"
        assert child.purpose == "subagent" and child.messages[-1].content.endswith(
            "核对项目代号。"
        )
        assert [message.content for message in child.messages[:3]] == [
            anchor,
            "主对话本轮结束。",
            FORK_PROMPT,
        ]
        (unfinished,) = child.messages[-2].tool_results
        assert unfinished.tool_call_id == "delegate-fork" and unfinished.is_error
        (complete,) = followup.messages[-1].tool_results
        assert complete.tool_call_id == "delegate-fork" and not complete.is_error


def test_first_git_chat_creates_team_dispatches_and_wakes_on_report(
    git_project, model_and_home
):
    with client() as http:
        session = new_session(http, register(http, git_project))
        run = submit(http, session, TEAM_PROMPT)
        wake_url = session + "/team/wake"
        try:
            done = finished(http, run)
            requests = [
                request
                for request in model_and_home.requests
                if request.purpose == "chat"
            ]
            assert requests, done
            assert "team_create" in {tool.name for tool in requests[0].tools}
            assert done["outcome"] == "success", (done["message"], done["timeline"])
            assert done["origin"] == "user"
            assert "team_task_create" in {tool.name for tool in requests[1].tools}
            response = http.get(session + "/team")
            response.raise_for_status()
            state = response.json()
            assert state["team"]["slug"] == "chat-team"
            assert [task["title"] for task in state["tasks"]] == ["核对入口"]
            (member,) = state["members"]
            worktree = Path(member["path"])
            assert member["name"] == "reader" and worktree != git_project
            assert git(worktree, "branch", "--show-current") == member["branch"]
            premature = http.post(wake_url, json={"model_id": 0})
            assert premature.status_code == 200
            assert premature.json() == {"session": None, "approvals": 0}
        finally:
            model_and_home.release_worker.set()
        report = poll(
            http,
            session + "/team",
            lambda state: any(REPORT in item["content"] for item in state["messages"]),
        )
        assert report["members"][0]["status"] == "idle"
        worker = next(
            request
            for request in model_and_home.requests
            if request.purpose == "subagent"
        )
        assert "核对入口并向 Lead 汇报。" in worker.reminder
        assert "write_file" not in {tool.name for tool in worker.tools}

        deferred = http.post(wake_url, json={"model_id": 0, "allow_start": False})
        assert deferred.status_code == 200
        assert deferred.json() == {"session": None, "approvals": 0}
        rejected = http.post(wake_url, json={"model_id": 99})
        assert rejected.status_code == 400
        admitted = http.post(wake_url, json={"model_id": 0})
        admitted.raise_for_status()
        wake = admitted.json()["session"]["run"]
        assert wake["origin"] == "team" and wake["id"] != run.rsplit("/", 1)[-1]
        assert wake["session_id"] == session.rsplit("/", 1)[-1]
        continued = finished(http, session + "/runs/" + wake["id"])
        assert continued["outcome"] == "success"
        assert "Lead 已根据队员报告完成汇总。" in json.dumps(
            continued["timeline"], ensure_ascii=False
        )
        assert (
            sum(
                REPORT in request.reminder
                for request in model_and_home.requests
                if request.purpose == "chat"
            )
            == 1
        )
        duplicate = http.post(wake_url, json={"model_id": 0})
        assert duplicate.status_code == 200
        assert duplicate.json() == {"session": None, "approvals": 0}


def test_chat_cannot_bootstrap_a_team_from_plan_mode(git_project, model_and_home):
    with client() as http:
        session = new_session(http, register(http, git_project))
        run = submit(http, session, TEAM_PROMPT, mode="plan")
        finished(http, run)
        assert "team_create" not in {
            tool.name for tool in model_and_home.requests[0].tools
        }
        assert not (git_project / ".zhisway" / "teams").exists()
        assert not any(
            request.purpose == "subagent" for request in model_and_home.requests
        )
