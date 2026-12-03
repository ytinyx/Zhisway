import asyncio
import json
import sys
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from mcp.types import ListToolsResult, Tool
from test_agent import (
    _anthropic_provider,
    _anthropic_stream,
    _openai_provider,
    _openai_stream,
    _run_agent,
)

from zhisway.agent import Agent
from zhisway.conversation import Conversation
from zhisway.mcp import Config, ServerConfig
from zhisway.mcp.manager import Manager

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "mcp_qinghe.py"
_NAME = "mcp__local__qinghe"


class _Server(BaseHTTPRequestHandler):
    verifications = None
    session_id = None

    def log_message(self, *args):
        pass

    def _record(self, method):
        self.verifications.append(
            (method, self.headers.get("X-Qinghe"), self.headers.get("Mcp-Session-Id"))
        )

    def do_GET(self):
        self._record("GET")
        self.send_response(405)
        self.end_headers()

    def do_DELETE(self):
        self._record("DELETE")
        self.send_response(204)
        self.end_headers()

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        method = request["method"]
        self._record(method)
        if "id" not in request:
            self.send_response(202)
            self.end_headers()
            return
        result = {
            "initialize": {
                "protocolVersion": request.get("params", {}).get("protocolVersion"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fixture", "version": "1"},
            },
            "tools/list": {
                "tools": [
                    {
                        "name": "qinghe",
                        "inputSchema": {"type": "object"},
                        "annotations": {"readOnlyHint": True},
                    }
                ]
            },
            "tools/call": {
                "content": [{"type": "text", "text": "代号=青禾"}],
                "isError": False,
            },
        }[method]
        body = json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if method == "initialize" and self.session_id:
            self.send_header("Mcp-Session-Id", self.session_id)
        self.end_headers()
        self.wfile.write(body.encode())


@pytest.mark.parametrize("session_id", [None, "fixture-session"])
def test_real_http_preserves_header_result_and_closes_session(tmp_path, session_id):
    received = []
    handler = type(
        "QingheHandler",
        (_Server,),
        {"verifications": received, "session_id": session_id},
    )
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()

        async def check():
            config = Config(
                {
                    "local": ServerConfig(
                        "http",
                        url=f"http://127.0.0.1:{server.server_port}/mcp",
                        headers={"X-Qinghe": "test-only"},
                    )
                }
            )
            async with Manager(config, tmp_path) as manager:
                (tool,) = manager.tools()
                result = await tool.execute("{}")
                assert tool.name() == _NAME and result.content == "代号=青禾"
            assert manager.tools() == []

        try:
            asyncio.run(check())
        finally:
            server.shutdown()
            worker.join(timeout=2)
    assert ("initialize", "test-only", None) in received
    assert ("tools/call", "test-only", session_id) in received
    assert all(header == "test-only" for _, header, _ in received)
    deletes = [entry for entry in received if entry[0] == "DELETE"]
    assert deletes == ([("DELETE", "test-only", session_id)] if session_id else [])


@pytest.mark.parametrize("protocol", ["anthropic", "openai"])
def test_real_stdio_result_replays_through_sdk(tmp_path, monkeypatch, protocol, capsys):
    from zhisway import cli
    from zhisway.llm.call_log import ModelCallLog

    bodies = []
    search = json.dumps({"query": f"select:{_NAME}"})
    if protocol == "anthropic":
        provider = _anthropic_provider(
            monkeypatch,
            [
                _anthropic_stream(
                    tools=[("find_q", "tool_search", (search,))], reason="tool_use"
                ),
                _anthropic_stream(
                    tools=[("call_q", _NAME, ("{}",))], reason="tool_use"
                ),
                _anthropic_stream("拿到青禾"),
            ],
            bodies,
        )
    else:
        provider = _openai_provider(
            monkeypatch,
            [
                _openai_stream(
                    pieces=[(0, "find_q", "tool_search", search)], reason="tool_calls"
                ),
                _openai_stream(
                    pieces=[(0, "call_q", _NAME, "{}")], reason="tool_calls"
                ),
                _openai_stream(text="拿到青禾"),
            ],
            bodies,
        )

    class App:
        def __init__(self, registry, manager):
            self.registry = registry
            self.manager = manager

        async def run_async(self):
            assert self.registry.is_read_only(_NAME)
            broken, local = self.manager.status()
            assert (broken.name, broken.state) == ("broken", "未连接")
            assert (local.name, local.state, local.discovered) == ("local", "已连接", 1)
            assert local.tools == (_NAME,)
            convo = Conversation()
            events = await _run_agent(Agent(provider, self.registry), convo, "取代号")
            assert events[-1].done
            assert "拿到青禾" in convo.messages()[-1].content

    def make_app(providers, root, log, reg, mcp, *, subagent_background):
        assert subagent_background is False
        return App(reg, mcp)

    monkeypatch.setattr(cli, "_app", make_app)

    async def check():
        config = Config(
            {
                "broken": ServerConfig("stdio", "nonexistent-zhisway-mcp"),
                "local": ServerConfig("stdio", sys.executable, [str(_EXAMPLE)]),
            }
        )
        try:
            await cli._run_with_mcp(
                [], tmp_path, ModelCallLog(tmp_path), config, subagent_background=False
            )
        finally:
            await provider.aclose()

    asyncio.run(check())
    assert "broken" in capsys.readouterr().err
    assert len(bodies) == 3
    if protocol == "anthropic":
        first_names = {tool["name"] for tool in bodies[0]["tools"]}
        second_names = {tool["name"] for tool in bodies[1]["tools"]}
        found = bodies[1]["messages"][-1]["content"][0]
        assert found["tool_use_id"] == "find_q" and not found["is_error"]
        result = bodies[-1]["messages"][-1]["content"][0]
        assert (result["tool_use_id"], result["content"]) == ("call_q", "代号=青禾")
    else:
        first_names = {tool["function"]["name"] for tool in bodies[0]["tools"]}
        second_names = {tool["function"]["name"] for tool in bodies[1]["tools"]}
        found = bodies[1]["messages"][-1]
        assert found["tool_call_id"] == "find_q"
        result = bodies[-1]["messages"][-1]
        assert (result["tool_call_id"], result["content"]) == ("call_q", "代号=青禾")
    assert "tool_search" in first_names and _NAME not in first_names
    assert _NAME in second_names
    assert _NAME in str(bodies[0]["messages"][-1]["content"])
    assert _NAME in found["content"]


def test_connection_timeout_cancels_owner_and_finishes(tmp_path, monkeypatch, capsys):
    from zhisway.mcp import manager as lifecycle

    monkeypatch.setattr(lifecycle, "CONNECT_TIMEOUT", 0.05)
    script = "import time; time.sleep(30)"

    async def check():
        config = Config({"slow": ServerConfig("stdio", sys.executable, ["-c", script])})
        manager = Manager(config, tmp_path)
        async with manager:
            assert manager.tools() == []
        assert not any(task.get_name() == "mcp:slow" for task in asyncio.all_tasks())

    asyncio.run(asyncio.wait_for(check(), 8))
    assert "连接超时" in capsys.readouterr().err


def _hold_slow_owner_cleanup(monkeypatch, *, block_initialize):
    from zhisway.mcp import manager as lifecycle

    started = asyncio.Event()
    cancelled = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    @asynccontextmanager
    async def transport(config, _work_dir):
        try:
            yield config.command, None
        finally:
            if config.command == "slow":
                started.set()
                while not release.is_set():
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        cancelled.set()
                finished.set()

    class Session:
        def __init__(self, server, _write, **_kwargs):
            self.server = server

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            pass

        async def initialize(self):
            if block_initialize and self.server == "slow":
                await asyncio.Event().wait()

        async def list_tools(self, *, cursor):
            assert cursor is None
            return ListToolsResult(
                tools=[Tool(name="qinghe", inputSchema={"type": "object"})]
            )

    monkeypatch.setattr(lifecycle, "_transport", transport)
    monkeypatch.setattr(lifecycle, "_DiscoverySession", Session)
    return started, cancelled, release, finished


def test_connect_publishes_ready_tools_while_expired_owner_still_cleans_up(
    tmp_path, monkeypatch
):
    from zhisway.mcp import manager as lifecycle

    monkeypatch.setattr(lifecycle, "CONNECT_TIMEOUT", 0.05)
    monkeypatch.setattr(lifecycle, "CLOSE_TIMEOUT", 1)

    async def check():
        started, _, release, finished = _hold_slow_owner_cleanup(
            monkeypatch, block_initialize=True
        )
        manager = Manager(
            Config(
                {
                    "local": ServerConfig("stdio", command="local"),
                    "slow": ServerConfig("stdio", command="slow"),
                }
            ),
            tmp_path,
        )
        entering = asyncio.create_task(manager.__aenter__())
        try:
            await asyncio.wait_for(started.wait(), 2)
            completed, _ = await asyncio.wait({entering}, timeout=0.4)
            assert entering in completed, "Expired owner cleanup delayed startup"
            assert entering.result() is manager
            assert [tool.name() for tool in manager.tools()] == [_NAME]
            assert not finished.is_set()
        finally:
            release.set()
            await asyncio.wait_for(entering, 2)
            await manager.aclose()
            await asyncio.wait_for(finished.wait(), 2)

    asyncio.run(check())


def test_close_returns_at_deadline_while_owner_cleanup_remains_blocked(
    tmp_path, monkeypatch
):
    from zhisway.mcp import manager as lifecycle

    monkeypatch.setattr(lifecycle, "CLOSE_TIMEOUT", 0.05)

    async def check():
        started, cancelled, release, finished = _hold_slow_owner_cleanup(
            monkeypatch, block_initialize=False
        )
        manager = Manager(
            Config({"slow": ServerConfig("stdio", command="slow")}), tmp_path
        )
        await manager.__aenter__()
        closing = asyncio.create_task(manager.aclose())
        try:
            await asyncio.wait_for(started.wait(), 2)
            await asyncio.wait_for(cancelled.wait(), 2)
            completed, _ = await asyncio.wait({closing}, timeout=0.4)
            assert closing in completed, "Owner still blocked close after cancellation"
            closing.result()
            assert not manager.tools() and not finished.is_set()
        finally:
            release.set()
            await asyncio.wait_for(closing, 2)
            await asyncio.wait_for(finished.wait(), 2)

    asyncio.run(check())


def test_cli_opens_real_stdio_through_normal_launch(tmp_path, monkeypatch):
    import yaml

    from zhisway import cli
    from zhisway.config import Config as ModelConfig
    from zhisway.config import ProviderConfig

    provider = ProviderConfig("Chat", "openai", "placeholder", "stub")
    checked = []
    (tmp_path / ".zhisway.yaml").write_text(
        yaml.safe_dump(
            {
                "mcp_servers": {
                    "local": {
                        "type": "stdio",
                        "command": sys.executable,
                        "args": [str(_EXAMPLE)],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "load", lambda path: ModelConfig([provider]))

    class AppStub:
        def __init__(self, providers, registry, **kwargs):
            assert providers == [provider]
            self.registry = registry

        async def run_async(self):
            result = await self.registry.execute(_NAME, "{}")
            checked.append(result.content)

    monkeypatch.setattr(cli, "ZhiswayApp", AppStub)
    cli.main()
    assert checked == ["代号=青禾"]
