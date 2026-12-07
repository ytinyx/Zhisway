import asyncio
import json

import pytest

pytest.importorskip("fastapi")
from desktop_support import (
    ScriptedModel,
    configure,
    new_session,
    poll,
    register,
    submit,
)
from fastapi.testclient import TestClient
from test_worktree_manager import repo as worktree_repo  # noqa: F401

from zhisway.desktop_api.app import create_app
from zhisway.llm import StreamEvent, ToolCall, Usage
from zhisway.worktree.manager import Manager


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    configure(tmp_path)
    model = ScriptedModel()
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda *args, **kwargs: model
    )
    with TestClient(
        create_app("desktop-token", profile_dir=tmp_path / "profile"),
        headers={"Authorization": "Bearer desktop-token"},
    ) as client:
        sessions = register(client, tmp_path)
        yield client, sessions, new_session(client, sessions), model


def write_skill(root, name, body, fields=""):
    folder = root / ".zhisway" / "skills" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Desktop slash fixture\n{fields}---\n{body}\n",
        encoding="utf-8",
    )


def archived_messages(root):
    [archive] = list(root.rglob("conversation.jsonl"))
    return [
        row
        for line in archive.read_text(encoding="utf-8").splitlines()
        if (row := json.loads(line))["type"] == "message"
    ]


def test_inline_slash_uses_fresh_skill_in_plan_and_keeps_user_text(desktop, tmp_path):
    client, sessions, session, model = desktop
    write_skill(tmp_path, "release-check", "PREVIOUS $ARGUMENTS")
    skills = client.get(sessions.removesuffix("/sessions") + "/skill-settings").json()
    assert any(skill["name"] == "release-check" for skill in skills["skills"])
    write_skill(
        tmp_path,
        "release-check",
        "RELEASE-DIRECTIVE $ARGUMENTS",
        "allowed-tools: [read_file, write_file]\n",
    )
    text = '/release-check "青禾 版本"  --verify'

    run = submit(client, session, text, mode="plan")
    result = poll(client, run, lambda value: value["status"] == "finished")

    assert result["outcome"] == "success"
    [request] = model.requests
    assert 'RELEASE-DIRECTIVE "青禾 版本"  --verify' in request.system.environment
    assert "PREVIOUS" not in request.system.environment
    assert request.messages[-1].content == text
    names = {tool.name for tool in request.tools}
    assert "read_file" in names and "write_file" not in names
    assert result["timeline"][0]["text"] == text
    assert archived_messages(tmp_path)[0]["content"] == text


def test_slash_skill_uses_bound_worktree_instead_of_main_workspace(request, monkeypatch):
    root = request.getfixturevalue("worktree_repo")
    configure(root)

    async def create_worktree():
        manager = await Manager.open(root)
        try:
            return (await manager.create("release", root)).path
        finally:
            await manager.close()

    worktree = asyncio.run(create_worktree())
    write_skill(root, "release-check", "MAIN-DIRECTIVE $ARGUMENTS")
    write_skill(worktree, "release-check", "WORKTREE-DIRECTIVE $ARGUMENTS")
    model = ScriptedModel()
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda *args, **kwargs: model
    )

    with TestClient(
        create_app("desktop-token", profile_dir=root / ".zhisway" / "profile"),
        headers={"Authorization": "Bearer desktop-token"},
    ) as client:
        session = new_session(client, register(client, worktree))
        run = submit(client, session, "/release-check --verify", mode="plan")
        result = poll(client, run, lambda value: value["status"] == "finished")

    assert result["outcome"] == "success"
    [request_to_model] = model.requests
    assert "WORKTREE-DIRECTIVE --verify" in request_to_model.system.environment
    assert "MAIN-DIRECTIVE" not in request_to_model.system.environment


@pytest.mark.parametrize(
    "text",
    ["/unknown-release", "/release-check/path.txt", r"/release-check\file.txt"],
)
def test_unmatched_slash_continues_as_plain_chat(desktop, tmp_path, text):
    client, _, session, model = desktop
    write_skill(tmp_path, "release-check", "RELEASE-DIRECTIVE")

    run = submit(client, session, text)
    result = poll(client, run, lambda value: value["status"] == "finished")
    assert result["outcome"] == "success"

    [request] = model.requests
    assert request.messages[-1].content == text
    assert "RELEASE-DIRECTIVE" not in request.system.environment


def test_fork_slash_uses_desktop_approval_and_archives_result_in_parent_turn(
    desktop, tmp_path, monkeypatch
):
    client, _, session, model = desktop
    write_skill(
        tmp_path,
        "isolated-release",
        "FORK-DIRECTIVE $ARGUMENTS",
        "mode: fork\nallowed-tools: [write_file]\n",
    )

    async def scripted(request):
        model.requests.append(request)
        if request.purpose == "chat":
            yield StreamEvent(text="plain reply", done=True, finish_reason="stop")
        elif not request.messages[-1].tool_results:
            yield StreamEvent(
                tool_calls=[
                    ToolCall(
                        "write-release",
                        "write_file",
                        '{"path":"release.txt","content":"approved"}',
                    )
                ],
                done=True,
                finish_reason="tool_calls",
            )
        else:
            yield StreamEvent(public_reasoning="fixture reasoning")
            yield StreamEvent(text="finished local-only-")
            yield StreamEvent(
                text="placeholder", done=True, finish_reason="stop", usage=Usage(4, 2)
            )

    monkeypatch.setattr(model, "stream", scripted)
    text = '/isolated-release "青禾 版本"'
    run = submit(client, session, text)
    waiting = poll(client, run, lambda value: value["pending"] or value["outcome"])

    assert waiting["pending"]
    [approval] = waiting["pending"]
    assert approval["name"] == "write_file"
    assert not (tmp_path / "release.txt").exists()
    response = client.post(
        run + "/approvals/" + approval["id"], json={"decision": "allow"}
    )
    assert response.status_code == 200
    result = poll(client, run, lambda value: value["status"] == "finished")
    assert result["outcome"] == "success"
    assert (tmp_path / "release.txt").read_text(encoding="utf-8") == "approved"
    assert [request.purpose for request in model.requests] == ["skill_fork"] * 2
    assert model.requests[0].messages[-1].content == 'FORK-DIRECTIVE "青禾 版本"'
    assert model.requests[0].include_public_reasoning
    assert "fixture reasoning" in "".join(
        row["text"] for row in result["timeline"] if row["type"] == "reasoning.delta"
    )
    visible_reply = "".join(
        row["text"] for row in result["timeline"] if row["type"] == "assistant.delta"
    )
    assert visible_reply == "finished [redacted]"
    messages = archived_messages(tmp_path)
    assert [row["turn_id"] for row in messages] == [result["id"]] * 2
    assert [row["origin"] for row in messages] == ["user"] * 2
    assert [item["content"] for item in messages] == [
        text,
        "finished [redacted]",
    ]
