import asyncio
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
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
from zhisway.tool import new_default_registry

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "mcp_qinghe.py"
_NAME = "mcp__local__qinghe"


class _Server(BaseHTTPRequestHandler):
    verifications = None

    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        method = request["method"]
        self.verifications.append((method, self.headers.get("X-Qinghe")))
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
        self.end_headers()
        self.wfile.write(body.encode())


def test_real_http_preserves_header_and_result(tmp_path):
    received = []
    handler = type("QingheHandler", (_Server,), {"verifications": received})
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
    assert ("tools/call", "test-only") in received
    assert all(header == "test-only" for _, header in received)


@pytest.mark.parametrize("protocol", ["anthropic", "openai"])
def test_real_stdio_result_replays_through_sdk(tmp_path, monkeypatch, protocol, capsys):
    bodies = []
    if protocol == "anthropic":
        provider = _anthropic_provider(
            monkeypatch,
            [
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
                    pieces=[(0, "call_q", _NAME, "{}")], reason="tool_calls"
                ),
                _openai_stream(text="拿到青禾"),
            ],
            bodies,
        )

    async def check():
        config = Config(
            {
                "broken": ServerConfig("stdio", "nonexistent-zhisway-mcp"),
                "local": ServerConfig("stdio", sys.executable, [str(_EXAMPLE)]),
            }
        )
        try:
            async with Manager(config, tmp_path) as manager:
                registry = new_default_registry(tmp_path)
                for tool in manager.tools():
                    registry.register(tool)
                assert registry.is_read_only(_NAME)
                convo = Conversation()
                events = await _run_agent(Agent(provider, registry), convo, "取代号")
                assert events[-1].done
                assert "拿到青禾" in convo.messages()[-1].content
            assert not manager.tools()
        finally:
            await provider.aclose()

    asyncio.run(check())
    assert "broken" in capsys.readouterr().err
    if protocol == "anthropic":
        result = bodies[-1]["messages"][-1]["content"][0]
        assert (result["tool_use_id"], result["content"]) == ("call_q", "代号=青禾")
    else:
        result = bodies[-1]["messages"][-1]
        assert (result["tool_call_id"], result["content"]) == ("call_q", "代号=青禾")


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
