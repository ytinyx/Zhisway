import asyncio
import json
import sys
from pathlib import Path
from threading import Event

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

from zhisway.desktop_api.app import create_app
from zhisway.llm import StreamEvent, ToolCall


def open_client(profile):
    return TestClient(
        create_app("local-only", profile_dir=profile),
        headers={"Authorization": "Bearer local-only"},
    )


def finished(client, run):
    return poll(client, run, lambda value: value["status"] == "finished", timeout=15)


def tool_end(snapshot):
    return [event for event in snapshot["timeline"] if event["type"] == "tool.end"]


def enable_fixture_mcp(client, workspace):
    settings = workspace + "/mcp-settings"
    example = Path(__file__).resolve().parents[1] / "examples" / "mcp_qinghe.py"
    response = client.post(
        settings,
        json={
            "name": "sprint19_fixture",
            "transport": "stdio",
            "command": sys.executable,
            "args": [str(example)],
        },
    )
    assert response.status_code == 200
    (server,) = [row for row in response.json() if row["name"] == "sprint19_fixture"]
    assert server["enabled"] is False
    enabled = settings + "/sprint19_fixture"
    assert client.put(enabled, json={"enabled": True}).status_code == 409
    assert (
        client.put(
            enabled, json={"enabled": True, "revision": server["revision"]}
        ).status_code
        == 200
    )


def test_native_tool_switch_applies_to_the_next_turn_in_the_same_session(
    tmp_path, monkeypatch
):
    configure(tmp_path)
    profile = tmp_path / "profile"
    model = ScriptedModel()
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda *args, **kw: model
    )
    with open_client(profile) as client:
        session = new_session(client, register(client, tmp_path))
        settings = "/v1/tool-settings/write_file"
        assert client.put(settings, json={"enabled": False}).status_code == 200
        denied = finished(client, submit(client, session, "edit disabled"))
        assert "write_file" not in {tool.name for tool in model.requests[0].tools}
        assert [event["result"]["status"] for event in tool_end(denied)] == ["denied"]
        assert not denied["pending"] and not (tmp_path / "created.txt").exists()

        assert client.put(settings, json={"enabled": True}).status_code == 200
        run = submit(client, session, "edit enabled", "second")
        pending = poll(client, run, lambda value: value["pending"])["pending"][0]
        assert pending["name"] == "write_file"
        response = client.post(
            run + "/approvals/" + pending["id"], json={"decision": "allow"}
        )
        assert response.status_code == 200
        assert finished(client, run)["outcome"] == "success"
        assert (tmp_path / "created.txt").read_text() == "fixture output"


def test_enabled_mcp_and_workspace_skill_are_usable_in_desktop_chat(
    tmp_path, monkeypatch
):
    pytest.importorskip("mcp")
    configure(tmp_path)
    skill = tmp_path / ".zhisway" / "skills" / "connector-demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: connector-demo\ndescription: Desktop activation fixture\n---\n"
        "SKILL-BODY-FROM-WORKSPACE\n",
        encoding="utf-8",
    )
    tool_name = "mcp__sprint19_fixture__qinghe"

    class ConnectorModel(ScriptedModel):
        async def stream(self, request):
            actions = [
                ("load_skill", {"name": "connector-demo"}),
                ("tool_search", {"query": "select:" + tool_name}),
                (tool_name, {}),
            ]
            index = len(self.requests)
            self.requests.append(request)
            if index < len(actions):
                name, args = actions[index]
                yield StreamEvent(
                    tool_calls=[ToolCall(str(index), name, json.dumps(args))],
                    done=True,
                    finish_reason="tool_calls",
                )
            else:
                yield StreamEvent(
                    text="连接器调用完成", done=True, finish_reason="stop"
                )

    model = ConnectorModel()
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda *args, **kw: model
    )
    with open_client(tmp_path / "profile") as client:
        base = register(client, tmp_path)
        workspace = base.removesuffix("/sessions")
        visible = client.get(workspace + "/skill-settings").json()
        assert any(row["name"] == "connector-demo" for row in visible["skills"])
        enable_fixture_mcp(client, workspace)

        run = submit(client, new_session(client, base), "验证连接器")
        result = finished(client, run)
        assert result["outcome"] == "success"
        names = [{tool.name for tool in request.tools} for request in model.requests]
        assert {"tool_search", "load_skill"} <= names[0]
        assert tool_name not in names[0] and tool_name in names[2]
        assert "SKILL-BODY-FROM-WORKSPACE" in str(model.requests[1].system)
        assert [row["result"]["status"] for row in tool_end(result)] == [
            "succeeded"
        ] * 3
        assert "代号=青禾" in json.dumps(result["timeline"], ensure_ascii=False)


def test_plan_skips_mcp_connection_and_stop_releases_a_pending_connection(
    tmp_path, monkeypatch
):
    configure(tmp_path)
    started, closed = Event(), Event()

    class WaitingManager:
        def __init__(self, *_):
            pass

        async def __aenter__(self):
            started.set()
            await asyncio.Event().wait()

        async def aclose(self):
            closed.set()

    model = ScriptedModel()
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda *args, **kw: model
    )
    monkeypatch.setattr("zhisway.desktop_api.turn_connectors.Manager", WaitingManager)
    with open_client(tmp_path / "profile") as client:
        base = register(client, tmp_path)
        enable_fixture_mcp(client, base.removesuffix("/sessions"))
        session = new_session(client, base)

        plan = finished(client, submit(client, session, "review", mode="plan"))
        assert plan["outcome"] == "success" and not started.is_set()
        assert not plan["changes_incomplete"]

        run = submit(client, session, "start", "second")
        assert started.wait(timeout=5)
        assert client.post(run + "/stop").status_code == 200
        result = finished(client, run)
        assert result["outcome"] == "cancelled" and closed.is_set()
        assert len(model.requests) == 1
