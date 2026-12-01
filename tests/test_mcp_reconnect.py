import asyncio
import json
from contextlib import asynccontextmanager

import anyio
import httpx
import pytest
from mcp import types
from mcp.shared.message import SessionMessage

from zhisway.mcp import Config, ServerConfig
from zhisway.mcp import manager as lifecycle


def _initialization(version, *, server_version="1"):
    return {
        "protocolVersion": version,
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "fixture", "version": server_version},
    }


def _definition():
    return {
        "name": "qinghe",
        "description": "Read the fixture code name",
        "inputSchema": {"type": "object"},
        "annotations": {"readOnlyHint": True},
    }


def _result():
    return {"content": [{"type": "text", "text": "青禾"}], "isError": False}


def test_stdio_eof_reconnects_once_for_concurrent_calls(tmp_path, monkeypatch):
    senders = []
    opened = []
    calls = []

    @asynccontextmanager
    async def transport(config, work_dir):
        replies, read = anyio.create_memory_object_stream(0)
        write, requests = anyio.create_memory_object_stream(0)
        senders.append(replies)
        generation = len(senders)
        opened.append((config.command, work_dir))

        async def serve():
            async with replies, requests:
                async for message in requests:
                    request = message.message.root
                    if not isinstance(request, types.JSONRPCRequest):
                        continue
                    if request.method == "initialize":
                        result = _initialization(request.params["protocolVersion"])
                    elif request.method == "tools/list":
                        result = {"tools": [_definition()]}
                    else:
                        assert request.method == "tools/call"
                        calls.append((generation, request.params["arguments"]["seq"]))
                        result = _result()
                    await replies.send(
                        SessionMessage(
                            types.JSONRPCMessage(
                                types.JSONRPCResponse(
                                    jsonrpc="2.0", id=request.id, result=result
                                )
                            )
                        )
                    )

        worker = asyncio.create_task(serve())
        try:
            yield read, write
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    monkeypatch.setattr(lifecycle, "_transport", transport)

    async def check():
        config = ServerConfig("stdio", command="pinned-command")
        async with lifecycle.Manager(Config({"demo": config}), tmp_path) as manager:
            (tool,) = manager.tools()
            assert (await tool.execute('{"seq": 0}')).content == "青禾"
            await senders[0].aclose()
            config.command = "replacement-command"
            results = await asyncio.gather(
                tool.execute('{"seq": 1}'), tool.execute('{"seq": 2}')
            )
            assert all(result.content == "青禾" for result in results)
            assert manager.tools() == [tool]

    asyncio.run(asyncio.wait_for(check(), 5))
    assert opened == [("pinned-command", tmp_path)] * 2
    assert calls[0] == (1, 0) and sorted(calls[1:]) == [(2, 1), (2, 2)]


class _HttpSessionFixture:
    def __init__(self, monkeypatch, *, change=None, expired=True):
        self.opened = []
        self.calls = []
        self.closes = []
        self.change = change
        self.expired = expired
        self.replacing = asyncio.Event()
        self.allow_replace = asyncio.Event()
        self.allow_replace.set()
        client_type = httpx.AsyncClient

        def client(**kwargs):
            return client_type(transport=httpx.MockTransport(self.respond), **kwargs)

        monkeypatch.setattr(lifecycle.httpx, "AsyncClient", client)

    async def respond(self, request):
        assert request.headers["X-Fixture-Auth"] == "fixture-only"
        session_id = request.headers.get("Mcp-Session-Id")
        if request.method == "GET":
            return httpx.Response(405)
        if request.method == "DELETE":
            self.closes.append(session_id)
            return httpx.Response(204)

        payload = json.loads(request.content)
        if "id" not in payload:
            return httpx.Response(202)
        method = payload["method"]
        response = {"jsonrpc": "2.0", "id": payload["id"]}
        if method == "initialize":
            new_session = f"session-{len(self.opened) + 1}"
            self.opened.append(new_session)
            assert session_id is None
            replacing = len(self.opened) > 1
            if replacing:
                self.replacing.set()
                await self.allow_replace.wait()
            response["result"] = _initialization(
                payload["params"]["protocolVersion"],
                server_version="2" if replacing and self.change == "server" else "1",
            )
            return httpx.Response(
                200, headers={"Mcp-Session-Id": new_session}, json=response
            )
        if method == "tools/list":
            definition = _definition()
            if session_id != "session-1":
                if self.change == "input":
                    definition["inputSchema"]["required"] = ["address"]
                elif self.change == "output":
                    definition["outputSchema"] = {"type": "object"}
                elif self.change == "read-only":
                    definition["annotations"]["readOnlyHint"] = False
            response["result"] = {"tools": [definition]}
        else:
            assert method == "tools/call" and payload["params"]["name"] == "qinghe"
            self.calls.append(session_id)
            if self.expired and session_id == "session-1":
                return httpx.Response(404)
            if not self.expired and len(self.calls) == 1:
                response["error"] = {"code": 32600, "message": "Session terminated"}
            else:
                response["result"] = _result()
        return httpx.Response(200, json=response)


def _http_manager(tmp_path):
    config = ServerConfig(
        "http",
        url="https://fixture.test/mcp",
        headers={"X-Fixture-Auth": "fixture-only"},
    )
    return lifecycle.Manager(Config({"demo": config}), tmp_path)


def test_http_expiration_is_observed_without_replaying_failed_call(
    tmp_path, monkeypatch
):
    server = _HttpSessionFixture(monkeypatch)

    async def check():
        async with _http_manager(tmp_path) as manager:
            (tool,) = manager.tools()
            assert (await tool.execute("{}")).is_error
            assert server.opened == server.calls == ["session-1"]
            assert (await tool.execute("{}")).content == "青禾"
            assert manager.tools() == [tool]

    asyncio.run(asyncio.wait_for(check(), 5))
    assert server.calls == server.opened == server.closes == ["session-1", "session-2"]


def test_rpc_error_is_not_an_expired_http_session(tmp_path, monkeypatch):
    server = _HttpSessionFixture(monkeypatch, expired=False)

    async def check():
        async with _http_manager(tmp_path) as manager:
            (tool,) = manager.tools()
            assert (await tool.execute("{}")).is_error
            assert (await tool.execute("{}")).content == "青禾"

    asyncio.run(asyncio.wait_for(check(), 5))
    assert server.opened == ["session-1"]
    assert server.calls == ["session-1", "session-1"]


@pytest.mark.parametrize("change", ["server", "input", "output", "read-only"])
def test_reconnect_rejects_changed_identity_or_tool_definition(
    tmp_path, monkeypatch, change
):
    server = _HttpSessionFixture(monkeypatch, change=change)

    async def check():
        async with _http_manager(tmp_path) as manager:
            (tool,) = manager.tools()
            assert (await tool.execute("{}")).is_error
            assert (await tool.execute("{}")).is_error
            assert manager.tools() == [tool] and tool.category == "read"

    asyncio.run(asyncio.wait_for(check(), 5))
    assert server.opened == ["session-1", "session-2"]
    assert server.calls == ["session-1"]
    assert server.closes == server.opened


def test_cancelling_one_waiter_does_not_cancel_shared_reconnect(tmp_path, monkeypatch):
    server = _HttpSessionFixture(monkeypatch)
    server.allow_replace.clear()

    async def check():
        async with _http_manager(tmp_path) as manager:
            (tool,) = manager.tools()
            assert (await tool.execute("{}")).is_error
            first = asyncio.create_task(tool.execute("{}"))
            await asyncio.wait_for(server.replacing.wait(), 1)
            second = asyncio.create_task(tool.execute("{}"))
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            server.allow_replace.set()
            assert (await second).content == "青禾"

    asyncio.run(asyncio.wait_for(check(), 5))
    assert server.opened == server.calls == ["session-1", "session-2"]


def test_manager_close_interrupts_reconnect_without_dispatch(tmp_path, monkeypatch):
    server = _HttpSessionFixture(monkeypatch)
    server.allow_replace.clear()

    async def check():
        async with _http_manager(tmp_path) as manager:
            (tool,) = manager.tools()
            assert (await tool.execute("{}")).is_error
            calling = asyncio.create_task(tool.execute("{}"))
            await asyncio.wait_for(server.replacing.wait(), 1)
            await asyncio.wait_for(manager.aclose(), 1)
            assert (await calling).is_error
            assert (await tool.execute("{}")).is_error

    asyncio.run(asyncio.wait_for(check(), 5))
    assert server.opened == ["session-1", "session-2"]
    assert server.calls == ["session-1"]


def test_reconnect_obeys_connection_deadline(tmp_path, monkeypatch):
    server = _HttpSessionFixture(monkeypatch)
    server.allow_replace.clear()

    async def check():
        async with _http_manager(tmp_path) as manager:
            (tool,) = manager.tools()
            assert (await tool.execute("{}")).is_error
            monkeypatch.setattr(lifecycle, "CONNECT_TIMEOUT", 0.05)
            assert (await asyncio.wait_for(tool.execute("{}"), 1)).is_error

    asyncio.run(asyncio.wait_for(check(), 5))
    assert server.opened == ["session-1", "session-2"]
    assert server.calls == ["session-1"]
