import asyncio
from pathlib import Path
from threading import Event

import pytest

pytest.importorskip("fastapi")
from desktop_support import configure, new_session, poll, register, submit
from test_desktop_model_providers import CATALOG, add_provider, provider
from test_desktop_subagents import SubagentProvider, client, finished, use_provider
from test_worktree_manager import repo as worktree_repo  # noqa: F401

from zhisway.compact.layer1 import build_preview, spill_single
from zhisway.compact.state import SessionContext
from zhisway.desktop_api.side_chats import snapshot_messages
from zhisway.llm import Message, StreamEvent, ToolCall, ToolResult
from zhisway.worktree.manager import Manager


@pytest.fixture
def project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    root = tmp_path / "project"
    configure(root)
    return root


def fork(http, parent, *, request_id="fork", role="explore"):
    result = http.post(
        parent + "/side-chats",
        json={
            "request_id": request_id,
            "model_id": 0,
            **({"role": role} if role is not None else {}),
        },
    )
    result.raise_for_status()
    return result.json()


def test_side_chat_restores_its_snapshot_and_its_own_followups(project, monkeypatch):
    provider = SubagentProvider()
    use_provider(monkeypatch, provider)
    with client() as http:
        sessions = register(http, project)
        parent = new_session(http, sessions)
        assert finished(http, submit(http, parent, "主对话：初始资料", "main"))["saved"]
        branch = fork(http, parent)
        assert fork(http, parent) == branch
        branch_url = sessions + "/" + branch["id"]
        assert finished(http, submit(http, branch_url, "侧边：第一次追问"))["saved"]
        branch_request = provider.requests[-1]
        assert [m.content for m in branch_request.messages if m.role == "user"] == [
            "主对话：初始资料",
            "侧边：第一次追问",
        ]
        tools = {tool.name for tool in branch_request.tools}
        assert "read_file" in tools
        assert {"write_file", "bash", "agent"}.isdisjoint(tools)
        assert finished(http, submit(http, parent, "主对话：独立续写", "main2"))[
            "saved"
        ]
        assert all(
            m.content != "侧边：第一次追问" for m in provider.requests[-1].messages
        )
        assert [item["session_id"] for item in http.get(sessions).json()] == [
            parent.rsplit("/", 1)[-1]
        ]

    with client() as http:
        sessions = register(http, project)
        parent = sessions + "/" + parent.rsplit("/", 1)[-1]
        assert http.get(parent + "/side-chats").json() == [branch]
        assert fork(http, parent) == branch
        branch_url = sessions + "/" + branch["id"]
        assert finished(http, submit(http, branch_url, "侧边：重启后追问"))["saved"]
        assert [
            m.content for m in provider.requests[-1].messages if m.role == "user"
        ] == [
            "主对话：初始资料",
            "侧边：第一次追问",
            "侧边：重启后追问",
        ]


def test_side_chat_can_start_without_a_subagent_role(project, monkeypatch):
    model = SubagentProvider()
    use_provider(monkeypatch, model)
    roles = project / ".zhisway" / "agents"
    roles.mkdir()
    (roles / "general-purpose.md").write_text(
        "---\nname: general-purpose\ndescription: Independent worktree only.\n"
        "isolation: worktree\n---\nCheck files.\n",
        encoding="utf-8",
    )
    with client() as http:
        sessions = register(http, project)
        parent = new_session(http, sessions)
        assert finished(http, submit(http, parent, "Main snapshot", "main"))["saved"]
        response = http.post(
            parent + "/side-chats",
            json={"request_id": "standalone", "model_id": 0, "title": "Side chat"},
        )
        response.raise_for_status()
        branch = response.json()
        assert branch["role"] is None
        assert http.get(parent + "/side-chats").json() == [branch]
        branch_url = sessions + "/" + branch["id"]
        explicit = http.post(
            parent + "/side-chats",
            json={
                "request_id": "legacy",
                "role": "general-purpose",
                "model_id": 0,
            },
        )
        assert (explicit.status_code, explicit.json()["code"]) == (409, "side_chat_role")
        assert finished(http, submit(http, branch_url, "Side followup"))["saved"]
        request = model.requests[-1]
        assert [message.content for message in request.messages if message.role == "user"] == [
            "Main snapshot",
            "Side followup",
        ]
        tools = {tool.name for tool in request.tools}
        assert {"read_file", "write_file", "bash"} <= tools
        assert "agent" not in tools and not any(name.startswith("team_") for name in tools)

    with client() as http:
        sessions = register(http, project)
        parent = sessions + "/" + parent.rsplit("/", 1)[-1]
        assert http.get(parent + "/side-chats").json() == [branch]
        branch_url = sessions + "/" + branch["id"]
        assert finished(http, submit(http, branch_url, "Side after restart"))["saved"]
        assert [
            message.content
            for message in model.requests[-1].messages
            if message.role == "user"
        ] == ["Main snapshot", "Side followup", "Side after restart"]


def test_empty_parent_and_branch_survive_restart_and_deletion_is_guarded(
    project, monkeypatch
):
    use_provider(monkeypatch, SubagentProvider())
    with client() as http:
        sessions = register(http, project)
        parent = new_session(http, sessions)
        branch = fork(http, parent)
        parent_id = parent.rsplit("/", 1)[-1]
    with client() as http:
        sessions = register(http, project)
        parent = sessions + "/" + parent_id
        branch_url = sessions + "/" + branch["id"]
        assert http.get(parent).json()["history"] == []
        assert http.get(branch_url).json()["history"] == []
        assert http.get(parent + "/side-chats").json() == [branch]
        assert finished(http, submit(http, parent, "第一条主对话"))["saved"]
        assert http.get(parent).json()["title"] == "第一条主对话"
        conflict = http.post(
            parent + "/side-chats",
            json={"request_id": "fork", "role": "plan", "model_id": 0},
        )
        assert conflict.status_code == 409
        assert http.delete(parent).status_code == 409
        assert http.delete(branch_url).status_code == 200
        assert http.delete(parent).status_code == 200


def test_side_chat_refuses_changed_role_and_changed_model_endpoint(
    project, monkeypatch
):
    model = SubagentProvider()
    use_provider(monkeypatch, model)
    roles = project / ".zhisway" / "agents"
    roles.mkdir()
    role_path = roles / "local-review.md"
    role_definition = (
        "---\nname: local-review\ndescription: review\n---\nReview code.\n"
    )
    role_path.write_text(role_definition, encoding="utf-8")
    with client() as http:
        saved_provider = add_provider(http)
        sessions = register(http, project)
        parent = new_session(http, sessions)
        branch = http.post(
            parent + "/side-chats",
            json={"request_id": "fork", "role": "local-review", "model_id": 1},
        )
        branch.raise_for_status()
        side = branch.json()
        run_url = sessions + "/" + side["id"] + "/runs"
        request = {
            "request_id": "turn",
            "text": "Review",
            "model_id": 1,
            "model_key": side["model_key"],
        }
        role_path.write_text(
            role_definition + "Allow modifications.\n", encoding="utf-8"
        )
        response = http.post(run_url, json=request)
        assert (response.status_code, response.json()["code"]) == (
            409,
            "side_chat_role",
        )
        role_path.write_text(role_definition, encoding="utf-8")
        updated = http.patch(
            CATALOG + "/" + saved_provider["id"],
            json=provider(base_url="https://changed.invalid/v1"),
        )
        updated.raise_for_status()
        branches = http.get(parent + "/side-chats").json()
        assert branches[0]["model_id"] == -1
        response = http.post(run_url, json=request)
        assert (response.status_code, response.json()["code"]) == (
            409,
            "side_chat_model",
        )
        assert model.requests == []


@pytest.mark.parametrize("role", [None, "general-purpose"])
def test_side_chat_write_retains_ordinary_approval(project, monkeypatch, role):
    class WritingModel(SubagentProvider):
        async def stream(self, request):
            if request.messages[-1].content == "Write file":
                yield StreamEvent(
                    tool_calls=[
                        ToolCall(
                            "write-side",
                            "write_file",
                            '{"path":"side.txt","content":"side"}',
                        )
                    ],
                    done=True,
                    finish_reason="tool_calls",
                )
            else:
                async for event in super().stream(request):
                    yield event

    use_provider(monkeypatch, WritingModel())
    with client() as http:
        sessions = register(http, project)
        parent = new_session(http, sessions)
        side = fork(http, parent, role=role)
        branch = sessions + "/" + side["id"]
        run = submit(http, branch, "Write file")
        state = poll(http, run, lambda current: bool(current["pending"]))
        (approval,) = state["pending"]
        active = http.get("/v1/runtime").json()["side_active"]
        assert active["session_id"] == side["id"]
        assert active["main_session_id"] == parent.rsplit("/", 1)[-1]
        target = project / "side.txt"
        assert not target.exists()
        http.post(
            run + "/approvals/" + approval["id"], json={"decision": "allow"}
        ).raise_for_status()
        assert finished(http, run)["outcome"] == "success"
        assert target.read_text(encoding="utf-8") == "side"
        assert http.get(parent).json()["history"] == []


def test_main_and_side_runs_overlap_and_settle_independently(project, monkeypatch):
    main_started = Event()

    class ConcurrentModel(SubagentProvider):
        async def stream(self, request):
            question = request.messages[-1].content
            if question == "Main waits":
                self.requests.append(request)
                main_started.set()
                await asyncio.Event().wait()
            elif question == "Side needs approval":
                self.requests.append(request)
                yield StreamEvent(
                    tool_calls=[
                        ToolCall(
                            "side-write",
                            "write_file",
                            '{"path":"side.txt","content":"side write"}',
                        )
                    ],
                    done=True,
                    finish_reason="tool_calls",
                )
            else:
                async for event in super().stream(request):
                    yield event

    model = ConcurrentModel()
    use_provider(monkeypatch, model)
    with client() as http:
        sessions = register(http, project)
        parent = new_session(http, sessions)
        assert finished(http, submit(http, parent, "Main snapshot", "snapshot"))["saved"]
        side = fork(http, parent, role=None)
        side_url = sessions + "/" + side["id"]
        side_run = submit(http, side_url, "Side needs approval")
        side_state = poll(http, side_run, lambda state: bool(state["pending"]))
        approval = side_state["pending"][0]["id"]

        main_run = submit(http, parent, "Main waits", "parallel")
        assert main_started.wait(5)
        lanes = http.get("/v1/runtime").json()
        assert lanes["active"]["run_id"] == main_run.rsplit("/", 1)[-1]
        assert lanes["side_active"]["run_id"] == side_run.rsplit("/", 1)[-1]
        assert lanes["side_active"]["pending"]
        assert http.delete(side_url).status_code == 409

        http.post(main_run + "/stop").raise_for_status()
        assert finished(http, main_run)["outcome"] == "cancelled"
        assert http.get("/v1/runtime").json()["active"] is None
        for index in range(12):
            turn = submit(http, parent, f"Main turn {index}", f"retained-{index}")
            assert finished(http, turn)["outcome"] == "success"
        assert http.get(side_run).json()["pending"][0]["id"] == approval
        http.post(side_run + "/approvals/" + approval, json={"decision": "allow"}).raise_for_status()
        assert finished(http, side_run)["outcome"] == "success"
        assert (project / "side.txt").read_text(encoding="utf-8") == "side write"
        assert http.get("/v1/runtime").json()["side_active"] is None

        messages = [
            [message.content for message in request.messages if message.role == "user"]
            for request in model.requests
        ]
        assert ["Main snapshot", "Main waits"] in messages
        assert messages[-1] == ["Main snapshot", "Side needs approval"]


def test_side_snapshot_relocates_managed_tool_spill_without_mutating_parent(project):
    parent = SessionContext.create(project)
    branch = SessionContext.create(project)
    content = "A spill with fixture-secret.\r\n"
    spill = spill_single(parent, "read-id", content)
    relative = spill.relative_to(parent.work_dir).as_posix()
    preview = build_preview(content, len(content.encode()), relative)
    messages = [
        Message("user", "Read source file."),
        Message("assistant", tool_calls=[ToolCall("read-id", "read_file", "{}")]),
        Message("tool", tool_results=[ToolResult("read-id", preview)]),
    ]
    snapshot = snapshot_messages(messages, parent, branch, ("fixture-secret",))
    output = snapshot[-1].tool_results[0].content
    assert "fixture-secret" not in output
    assert branch.session_id in output and parent.session_id not in output
    assert messages[-1].tool_results[0].content == preview
    assert (branch.spill_dir / "read-id").read_bytes() != spill.read_bytes()


def test_empty_bound_parent_keeps_checkout_in_both_sessions(request, monkeypatch):
    root = request.getfixturevalue("worktree_repo")
    home = root / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    main_streaming = Event()

    class WorktreeModel(SubagentProvider):
        async def stream(self, request):
            if request.messages[-1].content == "Uncommitted main question":
                self.requests.append(request)
                main_streaming.set()
                await asyncio.Event().wait()
            async for event in super().stream(request):
                yield event

    model = WorktreeModel()
    use_provider(monkeypatch, model)
    configure(root)

    async def create_worktree():
        manager = await Manager.open(root)
        try:
            return (await manager.create("side-chat", root)).path
        finally:
            await manager.close()

    worktree = asyncio.run(create_worktree())
    with client() as http:
        sessions = register(http, worktree)
        parent = new_session(http, sessions)
        branch = fork(http, parent)
        branch_url = sessions + "/" + branch["id"]
        assert Path(http.get(parent).json()["operation_path"]) == worktree
        assert Path(http.get(branch_url).json()["operation_path"]) == worktree
        assert finished(http, submit(http, branch_url, "Branch"))["outcome"] == "success"
        assert finished(http, submit(http, parent, "Main"))["outcome"] == "success"
        main_run = submit(http, parent, "Uncommitted main question", "stream")
        assert main_streaming.wait(5)
        side = fork(http, parent, request_id="during-stream")
        side_url = sessions + "/" + side["id"]
        side_run = submit(http, side_url, "Fork during main stream")
        assert finished(http, side_run)["outcome"] == "success"
        assert Path(http.get(side_url).json()["operation_path"]) == worktree
        assert [
            msg.content for msg in model.requests[-1].messages if msg.role == "user"
        ] == ["Main", "Fork during main stream"]
        assert http.get(main_run).json()["status"] == "running"
        http.post(main_run + "/stop").raise_for_status()
        assert finished(http, main_run)["outcome"] == "cancelled"
