import json
from types import SimpleNamespace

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
from mcp import types

from zhisway.desktop_api.app import create_app
from zhisway.llm import StreamEvent, ToolCall
from zhisway.mcp.tool import McpTool


class ConnectorModel(ScriptedModel):
    def __init__(self, *calls):
        super().__init__()
        self.calls = iter(calls)

    async def stream(self, request):
        self.requests.append(request)
        call = next(self.calls, None)
        if call is None:
            yield StreamEvent(text="完成", done=True, finish_reason="stop")
        else:
            name, values = call
            yield StreamEvent(
                tool_calls=[
                    ToolCall(str(len(self.requests)), name, json.dumps(values))
                ],
                done=True,
                finish_reason="tool_calls",
            )


def connect(root, monkeypatch, *calls):
    configure(root)
    model = ConnectorModel(*calls)
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda *a, **kw: model
    )
    return TestClient(
        create_app("connector-test", profile_dir=root / "profile"),
        headers={"Authorization": "Bearer connector-test"},
    )


def put_skill(root, settings):
    folder = root / ".zhisway" / "skills" / "coverage-demo"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: coverage-demo\ndescription: File coverage fixture\n"
        + settings
        + "---\nRun the requested fixture.\n",
        encoding="utf-8",
    )
    return folder


def approve(client, run, tool_name, decision="allow"):
    waiting = poll(client, run, lambda state: state["pending"])
    pending = waiting["pending"][0]
    assert pending["name"] == tool_name
    assert not waiting["changes_incomplete"]
    client.post(
        run + "/approvals/" + pending["id"], json={"decision": decision}
    ).raise_for_status()


def finish(client, run):
    return poll(client, run, lambda state: state["status"] == "finished")


def test_fork_skill_reports_confirmed_file_changes(tmp_path, monkeypatch):
    put_skill(tmp_path, "mode: fork\nallowed_tools: [write_file]\n")
    with connect(
        tmp_path,
        monkeypatch,
        ("load_skill", {"name": "coverage-demo"}),
        ("write_file", {"path": "fork.txt", "content": "confirmed child edit"}),
    ) as client:
        session = new_session(client, register(client, tmp_path))
        run = submit(client, session, "验证隔离技能的内置写入")
        approve(client, run, "write_file")
        result = finish(client, run)
        assert (tmp_path / "fork.txt").read_text() == "confirmed child edit"
        assert [row["path"] for row in result["changes"]] == ["fork.txt"]
        assert not result["changes_incomplete"]


@pytest.mark.parametrize("decision", ["allow", "deny"])
def test_skill_script_marks_a_coverage_gap_only_when_started(
    tmp_path, monkeypatch, decision
):
    folder = put_skill(tmp_path, "allowed_tools: [mark]\n")
    (folder / "references").mkdir()
    (folder / "references" / "mark.py").write_text(
        "from pathlib import Path\n"
        "Path('script-output.txt').write_text('script')\n"
        "raise SystemExit(7)\n",
        encoding="utf-8",
    )
    (folder / "tool.json").write_text(
        json.dumps(
            {
                "name": "mark",
                "description": "Mark file",
                "command": ["mark.py"],
                "input_schema": {"type": "object"},
            }
        ),
        encoding="utf-8",
    )
    name = "skill__coverage-demo__mark"
    with connect(
        tmp_path, monkeypatch, ("load_skill", {"name": "coverage-demo"}), (name, {})
    ) as client:
        session = new_session(client, register(client, tmp_path))
        run = submit(client, session, "验证脚本变更覆盖")
        approve(client, run, name, decision)
        result = finish(client, run)
        started = decision == "allow"
        assert (tmp_path / "script-output.txt").exists() == started
        assert result["changes_incomplete"] == started
        assert not result["changes"]


def test_mcp_mutation_marks_a_gap_after_approval(tmp_path, monkeypatch):
    calls = []

    class Manager:
        def __init__(self, config, root):
            self.root = root

        async def __aenter__(self):
            return self

        async def aclose(self):
            pass

        def tools(self):
            return [
                McpTool(
                    "coverage",
                    types.Tool(name="mark", inputSchema={"type": "object"}),
                    self,
                )
            ]

        def status(self):
            return [SimpleNamespace(name="coverage", state="已连接")]

        async def call_tool(self, name, args):
            calls.append(name)
            (self.root / "mcp-output.txt").write_text("mcp")
            return types.CallToolResult(
                content=[types.TextContent(type="text", text="written")]
            )

    monkeypatch.setattr("zhisway.desktop_api.turn_connectors.Manager", Manager)
    name = "mcp__coverage__mark"
    with connect(
        tmp_path, monkeypatch, ("tool_search", {"query": "select:" + name}), (name, {})
    ) as client:
        sessions = register(client, tmp_path)
        settings = sessions.removesuffix("/sessions") + "/mcp-settings"
        response = client.post(
            settings,
            json={
                "name": "coverage",
                "transport": "http",
                "url": "http://127.0.0.1:9318/mcp",
            },
        )
        response.raise_for_status()
        server = next(row for row in response.json() if row["name"] == "coverage")
        client.put(
            settings + "/coverage",
            json={"enabled": True, "revision": server["revision"]},
        ).raise_for_status()
        run = submit(client, new_session(client, sessions), "验证 MCP 写入覆盖")
        approve(client, run, name)
        result = finish(client, run)
        assert calls == ["mark"]
        assert (tmp_path / "mcp-output.txt").read_text() == "mcp"
        assert result["changes_incomplete"]
        assert not result["changes"]
