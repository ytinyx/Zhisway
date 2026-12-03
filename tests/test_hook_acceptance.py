import asyncio
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from test_hook_agent import Provider, setup
from test_hook_config import put, rule
from test_hook_runtime import command

from zhisway.agent import Agent
from zhisway.agent.runtime import SessionRuntime
from zhisway.compact.state import SessionContext
from zhisway.conversation import Conversation
from zhisway.hooks.engine import HookEngine
from zhisway.llm import ProviderError, StreamEvent, ToolCall
from zhisway.permission import Mode
from zhisway.permission.engine import new_engine
from zhisway.skills.service import SkillService
from zhisway.tool import new_default_registry


@pytest.fixture
def webhook():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, received))
            if self.path == "/timeout":
                time.sleep(0.6)
                return
            status, response = {
                "/block": (200, b'{"decision":"block","reason":"loopback policy"}'),
                "/bad": (200, b"incorrect JSON"),
                "/unavailable": (503, b""),
                "/stop": (204, b""),
            }[self.path]
            self.send_response(status)
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            worker.join()


def exact(field, value):
    return {"field": field, "match": {"type": "exact", "value": value}}


def writes(*names):
    return StreamEvent(
        done=True,
        finish_reason="tool_calls",
        tool_calls=[
            ToolCall(
                name, "write_file", json.dumps({"path": name, "content": "written"})
            )
            for name in names
        ],
    )


def success():
    return StreamEvent(text="done", done=True, finish_reason="stop")


async def run(agent, *, cancel=None, mode=Mode.BYPASS, skill=None):
    return [
        event
        async for event in agent.run(
            Conversation(), "synthetic input", mode, cancel, skill=skill
        )
    ]


def test_http_policy_via_agent_diagnoses_failures_and_preserves_tool_ids(
    tmp_path, webhook, capsys
):
    url, requests = webhook
    names = ("unavailable", "bad", "timeout", "block", "ordinary")
    project_rules = [
        rule(
            name,
            "PreToolUse",
            **{
                "if": {"all_of": [exact("tool_input.path", name)]},
                "action": {
                    "type": "http",
                    "url": url + "/" + name,
                    "include_fields": ["tool_input.path"] if name == "block" else [],
                },
                "timeout": "0.35s" if name == "timeout" else "2s",
            },
        )
        for name in names[:-1]
    ]
    (tmp_path / "block").write_text("preserved", encoding="utf-8")
    put(tmp_path, project_rules)
    home = tmp_path / "user"
    engine = HookEngine.load(tmp_path, home=home)
    engine.trust.grant(engine.config)
    provider = Provider([writes(*names), success()])
    agent = Agent(
        provider,
        new_default_registry(tmp_path),
        runtime=SessionRuntime(SessionContext.create(tmp_path), 128_000),
        permission_engine=new_engine(tmp_path, user_home=home),
        hooks=engine,
    )

    assert asyncio.run(run(agent))[-1].outcome == "success"
    assert [path for path, _ in requests] == ["/" + name for name in names[:-1]]
    assert all("tool_input" not in payload for _, payload in requests[:-1])
    assert requests[-1][1]["tool_input"] == {"path": "block"}
    assert requests[-1][1]["tool_call_id"] == "block"
    results = provider.requests[-1].messages[-1].tool_results
    assert [(result.tool_call_id, result.is_error) for result in results] == [
        (name, name == "block") for name in names
    ]
    assert "[hook block] loopback policy" in results[3].content
    assert (tmp_path / "block").read_text() == "preserved"
    assert all(
        (tmp_path / name).read_text() == "written" for name in names if name != "block"
    )
    diagnostic = capsys.readouterr().err
    assert all(value in diagnostic for value in ("HTTP 503", "[hook bad]", "动作超时"))


def test_stop_http_counts_only_visible_success_and_subagent_is_a_stub(
    tmp_path, webhook, capsys
):
    url, requests = webhook
    home = tmp_path / "user"
    put(
        home,
        [
            rule("stop", "Stop", action={"type": "http", "url": url + "/stop"}),
            rule(
                "reserved",
                "PreUserMessage",
                action={"type": "subagent", "agent_name": "release", "prompt": "check"},
                only_once=True,
            ),
        ],
    )
    registry = new_default_registry(tmp_path)
    skills = SkillService(tmp_path, registry, user_home=home)
    folder = tmp_path / ".zhisway/skills/fork-fixture"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: fork-fixture\ndescription: check\nmode: fork\n---\ncheck fixture",
        encoding="utf-8",
    )
    skills.reload()
    delegated = StreamEvent(
        done=True,
        finish_reason="tool_calls",
        tool_calls=[ToolCall("fork-id", "load_skill", '{"name":"fork-fixture"}')],
    )
    provider = Provider(
        [
            delegated,
            success(),
            success(),
            StreamEvent(err=ProviderError("request")),
            success(),
        ]
    )
    runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
    engine = HookEngine.load(tmp_path, home=home)
    agent = Agent(provider, registry, runtime=runtime, skills=skills, hooks=engine)

    async def check():
        assert "reserved  subagent [once]" in engine.describe()
        assert (await run(agent))[-1].outcome == "success"
        assert [request.purpose for request in provider.requests] == [
            "chat",
            "skill_fork",
            "chat",
        ]
        assert len(requests) == 1
        assert (await run(agent))[-1].err is not None
        cancel = asyncio.Event()
        cancel.set()
        assert (await run(agent, cancel=cancel))[-1].done
        assert (await run(agent, mode=Mode.PLAN))[-1].outcome == "success"
        assert len(requests) == 1

    asyncio.run(check())
    assert requests[0][0] == "/stop"
    assert requests[0][1] == {
        "event": "Stop",
        "session_id": runtime.session.session_id,
        "mode": str(Mode.BYPASS),
        "iteration": 2,
    }
    assert capsys.readouterr().err.count("[hook reserved]") == 1


def test_example_formats_success_and_is_skipped_on_failed_write(tmp_path):
    source = Path(__file__).resolve().parents[1] / "examples" / "hooks"
    folder = tmp_path / "examples" / "hooks"
    folder.mkdir(parents=True)
    script = folder / "actions.py"
    script.write_bytes((source / script.name).read_bytes())
    project = tmp_path / ".zhisway"
    project.mkdir()
    (project / "hooks.yaml").write_text(
        (source / "hooks.yaml")
        .read_text(encoding="utf-8")
        .replace("python examples/hooks/actions.py", command(script)),
        encoding="utf-8",
    )
    (project / "settings.yaml").write_text(
        'permissions:\n  deny: ["Write(fail.py)"]\n', encoding="utf-8"
    )
    home = tmp_path / "user"
    engine = HookEngine.load(tmp_path, home=home)
    assert len(engine.config.rules) == 3
    engine.trust.grant(engine.config)
    (tmp_path / "fail.py").write_text("x=  9\n", encoding="utf-8")
    provider = Provider(
        [
            StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCall(
                        name,
                        "write_file",
                        json.dumps({"path": name, "content": "x=  1\n"}),
                    )
                    for name in ("ordinary.py", "fail.py")
                ],
            ),
            success(),
        ]
    )
    runtime = SessionRuntime(SessionContext.create(tmp_path), 128_000)
    agent = Agent(
        provider,
        new_default_registry(tmp_path),
        runtime=runtime,
        permission_engine=new_engine(tmp_path, user_home=home),
        hooks=engine,
    )

    async def check():
        assert (await run(agent))[-1].outcome == "success"
        await asyncio.gather(*runtime.hook_state.jobs)
        assert (tmp_path / "ordinary.py").read_text() == "x = 1\n"
        assert (tmp_path / "fail.py").read_text() == "x=  9\n"
        results = provider.requests[-1].messages[-1].tool_results
        assert not results[0].is_error and results[1].is_error

    asyncio.run(check())


def test_shell_timeout_reports_and_allows_original_permission_flow(tmp_path, capsys):
    script = tmp_path / "slow.py"
    script.write_text("import time\ntime.sleep(5)\n", encoding="utf-8")
    rules = [
        rule(
            "timed",
            "PreToolUse",
            action={"type": "shell", "command": command(script)},
            timeout="0.35s",
        )
    ]
    _, _, provider, agent = setup(tmp_path, [writes("ordinary"), success()], rules)
    assert asyncio.run(run(agent))[-1].outcome == "success"
    assert (tmp_path / "ordinary").read_text() == "written"
    assert not provider.requests[-1].messages[-1].tool_results[0].is_error
    assert "[hook timed] PreToolUse · 动作超时" in capsys.readouterr().err
