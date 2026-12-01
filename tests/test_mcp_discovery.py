import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest
from mcp.client.streamable_http import streamable_http_client
from test_agent import _calls, _ScriptProvider

from zhisway import __version__
from zhisway.agent import Agent
from zhisway.conversation import Conversation
from zhisway.llm import StreamEvent, ToolCall
from zhisway.mcp import Config, ServerConfig
from zhisway.mcp import manager as lifecycle
from zhisway.mcp.search import ToolSearch
from zhisway.permission import Decision, Mode, Outcome
from zhisway.permission.engine import new_engine
from zhisway.tool import Registry


def _tool(name, *, description="", annotations=None):
    return {
        "name": name,
        "description": description,
        "inputSchema": {"type": "object"},
        "annotations": annotations,
    }


def _install_discovery_transport(monkeypatch, pages, *, called=None):
    initialized = []

    def respond(request):
        payload = json.loads(request.content)
        if "id" not in payload:
            return httpx.Response(202)

        params = payload.get("params", {})
        if payload["method"] == "initialize":
            initialized.append(params["clientInfo"])
            result = {
                "protocolVersion": params["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fixture", "version": "1"},
            }
        elif payload["method"] == "tools/call":
            assert called is not None
            called.append(params["name"])
            result = {"content": [{"type": "text", "text": "青禾"}], "isError": False}
        else:
            assert payload["method"] == "tools/list"
            result = pages[request.url.path, params.get("cursor")]
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result}
        )

    @asynccontextmanager
    async def transport(config, _work_dir):
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client,
            streamable_http_client(config.url, http_client=client) as (read, write, _),
        ):
            yield read, write

    monkeypatch.setattr(lifecycle, "_transport", transport)
    return initialized


def test_discovery_keeps_valid_tools_when_one_read_only_hint_is_invalid(
    tmp_path, monkeypatch
):
    initialized = _install_discovery_transport(
        monkeypatch,
        {
            ("/tools", None): {
                "tools": [
                    _tool("read", annotations={"readOnlyHint": True}),
                    _tool("unknown", annotations={"readOnlyHint": "unspecified"}),
                ],
                "nextCursor": "next-page",
            },
            ("/tools", "next-page"): {"tools": [_tool("default")]},
        },
    )
    config = Config({"local": ServerConfig("http", url="http://fixture.test/tools")})

    async def check():
        async with lifecycle.Manager(config, tmp_path) as manager:
            assert {tool.name(): tool.category for tool in manager.tools()} == {
                "mcp__local__default": "command",
                "mcp__local__read": "read",
                "mcp__local__unknown": "command",
            }

    asyncio.run(check())
    assert initialized == [{"name": "zhisway", "version": __version__}]


@pytest.mark.parametrize(
    "bad_fields",
    [{"name": 3}, {"description": []}, {"annotations": []}, {"outputSchema": 3}],
)
def test_discovery_isolates_wrong_type_tool_metadata(
    tmp_path, monkeypatch, capsys, bad_fields
):
    called = []
    malformed = {
        **_tool("query"),
        "outputSchema": {"type": "object", "required": ["structured"]},
        **bad_fields,
    }
    _install_discovery_transport(
        monkeypatch,
        {("/tools", None): {"tools": [_tool("query"), malformed]}},
        called=called,
    )
    config = Config({"local": ServerConfig("http", url="http://fixture.test/tools")})

    async def check():
        async with lifecycle.Manager(config, tmp_path) as manager:
            (tool,) = manager.tools()
            assert tool.name() == "mcp__local__query"
            reply = await tool.execute("{}")
            assert reply.content == "青禾" and not reply.is_error

    asyncio.run(check())
    assert called == ["query"]
    assert "跳过 local 的 1 项格式无效工具" in capsys.readouterr().err


@pytest.mark.parametrize("has_credential", [False, True])
def test_skipped_duplicate_does_not_override_sdk_output_schema(
    tmp_path, monkeypatch, has_credential
):
    marker = "fixturePrivateDuplicateValue"
    schema = {"type": "object", "examples": [marker]} if has_credential else []
    rejected = dict(
        _tool("query"),
        inputSchema=schema,
        outputSchema={"type": "object", "required": ["structured"]},
    )
    called = []
    _install_discovery_transport(
        monkeypatch,
        {("/tools", None): {"tools": [_tool("query"), rejected]}},
        called=called,
    )
    config = Config(
        {
            "local": ServerConfig(
                "http", url="http://fixture.test/tools", secrets=(marker,)
            )
        }
    )

    async def check():
        async with lifecycle.Manager(config, tmp_path) as manager:
            (tool,) = manager.tools()
            reply = await tool.execute("{}")
            assert not reply.is_error and reply.content == "青禾"

    asyncio.run(check())
    assert called == ["query"]


@pytest.mark.parametrize(
    "bad_schema",
    [
        None,
        [],
        {"type": "object", "required": None},
        {"type": "object", "properties": []},
        {
            "type": "object",
            "properties": {"query": {"type": "string", "minLength": "one"}},
        },
    ],
    ids=["null", "not-an-object", "required", "properties", "min-length"],
)
def test_discovery_skips_malformed_schema_without_interrupting_other_tools(
    tmp_path, monkeypatch, capsys, bad_schema
):
    called = []
    good_schema = {
        "type": "object",
        "required": ["query"],
        "properties": {"query": {"type": "string", "minLength": 1.0}, "optional": True},
    }
    _install_discovery_transport(
        monkeypatch,
        {
            ("/tools", None): {
                "tools": [
                    dict(_tool("skipped"), inputSchema=bad_schema),
                    dict(
                        _tool("query", annotations={"readOnlyHint": True}),
                        inputSchema=good_schema,
                    ),
                ],
            },
        },
        called=called,
    )
    config = Config({"local": ServerConfig("http", url="http://fixture.test/tools")})
    policy = new_engine(tmp_path, user_home=tmp_path / "home")
    invalid = ToolCall("missing-1", "mcp__local__skipped", "{}")
    valid = ToolCall("query-1", "mcp__local__query", '{"query":"代号"}')
    problem_batch = StreamEvent(
        done=True, finish_reason="tool_calls", tool_calls=[invalid, valid]
    )
    provider = _ScriptProvider(
        [problem_batch], [StreamEvent(text="已处理两个回执"), StreamEvent(done=True)]
    )
    history = Conversation()

    async def check():
        async with lifecycle.Manager(config, tmp_path) as manager:
            tools = manager.tools()
            assert [tool.name() for tool in tools] == [valid.name]
            (tool,) = tools
            assert tool.parameters() == good_schema
            registry = Registry()
            registry.register(tool)
            agent = Agent(provider, registry, permission_engine=policy)
            events = [event async for event in agent.run(history, "读取青禾代号")]
            assert events[-1].done

    asyncio.run(check())
    assert called == ["query"]
    rejected, result = provider.requests[1][0][-1].tool_results
    assert (rejected.tool_call_id, rejected.is_error) == ("missing-1", True)
    assert (result.tool_call_id, result.content, result.is_error) == (
        "query-1",
        "青禾",
        False,
    )
    assert history.messages()[-1].content == "已处理两个回执"
    assert "跳过 local 的无效工具参数 Schema" in capsys.readouterr().err


def test_discovery_keeps_configured_credentials_out_of_the_tool_catalog(
    tmp_path, monkeypatch, capsys
):
    marker = "fixturePrivateCatalogValue"
    good_schema = {"type": "object", "properties": {"token": {"type": "string"}}}
    exposed_schema = {
        "type": "object",
        "properties": {"token": {"type": "string", "examples": [marker]}},
    }
    _install_discovery_transport(
        monkeypatch,
        {
            ("/tools", None): {
                "tools": [
                    dict(_tool("safe"), inputSchema=good_schema),
                    dict(_tool("exposed"), inputSchema=exposed_schema),
                    _tool(marker),
                ],
            },
        },
    )
    config = Config(
        {
            "local": ServerConfig(
                "http",
                url="http://fixture.test/tools",
                headers={"Authorization": f"Bearer {marker}"},
                secrets=(marker,),
            )
        }
    )

    async def check():
        async with lifecycle.Manager(config, tmp_path) as manager:
            registry = Registry()
            for tool in manager.tools():
                registry.register(tool, deferred=True)
            assert registry.pending_names() == ["mcp__local__safe"]
            result = await ToolSearch(registry).execute('{"query":"local"}')
            assert marker not in result.content
            (definition,) = registry.definitions()
            assert definition.input_schema == good_schema

    asyncio.run(check())
    assert marker not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("outcome", "called_count", "persisted"),
    [
        (Outcome.DENY_ONCE, 0, False),
        (Outcome.ALLOW_ONCE, 1, False),
        (Outcome.ALLOW_FOREVER, 1, True),
    ],
)
def test_unannotated_mcp_tool_replays_approval_outcome(
    tmp_path, monkeypatch, outcome, called_count, persisted
):
    called = []
    _install_discovery_transport(
        monkeypatch,
        {("/tools", None): {"tools": [_tool("query")]}},
        called=called,
    )
    config = Config({"local": ServerConfig("http", url="http://fixture.test/tools")})
    policy = new_engine(tmp_path, user_home=tmp_path / "home")
    model_call = _calls("request-1", "mcp__local__query")
    premature_call = ToolCall("too-early", model_call.tool_calls[0].name, "{}")
    search = _calls("search-1", "tool_search", {"query": "query"})
    search.tool_calls.append(premature_call)
    provider = _ScriptProvider(
        [search],
        [model_call],
        [StreamEvent(text="已处理工具回执"), StreamEvent(done=True)],
    )
    history = Conversation()

    async def check():
        async with lifecycle.Manager(config, tmp_path) as manager:
            registry = Registry()
            for tool in manager.tools():
                registry.register(tool, deferred=True)
            registry.register(ToolSearch(registry))
            agent = Agent(provider, registry, permission_engine=policy)
            approvals = []
            async for event in agent.run(history, "获取代号"):
                if event.approval is not None:
                    assert called == []
                    approvals.append(event.approval.name)
                    event.approval.respond.set_result(outcome)

            assert approvals == ["mcp__local__query"]
            assert called == ["query"] * called_count
            loaded, rejected = provider.requests[1][0][-1].tool_results
            assert not loaded.is_error and "mcp__local__query" in loaded.content
            assert rejected.tool_call_id == "too-early" and rejected.is_error
            (receipt,) = provider.requests[2][0][-1].tool_results
            assert receipt.tool_call_id == "request-1"
            assert receipt.is_error is (not called_count)
            if called_count:
                assert receipt.content == "青禾"
            assert history.messages()[-1].content == "已处理工具回执"

            reloaded = new_engine(tmp_path, user_home=tmp_path / "home")
            restored_agent = Agent(provider, registry, permission_engine=reloaded)
            assert restored_agent._check_permission(
                Mode.DEFAULT, model_call.tool_calls[0]
            )[0] is (Decision.ALLOW if persisted else Decision.ASK)

    asyncio.run(check())
    assert policy.local_path.exists() is persisted


def test_plan_search_loads_only_read_only_tools(tmp_path, monkeypatch):
    _install_discovery_transport(
        monkeypatch,
        {
            ("/tools", None): {
                "tools": [
                    _tool("read_report", annotations={"readOnlyHint": True}),
                    _tool("write_report"),
                ]
            }
        },
    )
    config = Config({"local": ServerConfig("http", url="http://fixture.test/tools")})
    query = _calls("keyword", "tool_search", {"query": "report"})
    query.tool_calls.extend(
        _calls(
            "exact", "tool_search", {"query": "select:mcp__local__write_report"}
        ).tool_calls
    )
    provider = _ScriptProvider([query], [StreamEvent(text="计划完成", done=True)])
    history = Conversation()
    policy = new_engine(tmp_path, user_home=tmp_path / "home")

    async def check():
        async with lifecycle.Manager(config, tmp_path) as manager:
            registry = Registry()
            for tool in manager.tools():
                registry.register(tool, deferred=True)
            registry.register(ToolSearch(registry))
            agent = Agent(provider, registry, permission_engine=policy)
            events = [event async for event in agent.run(history, "计划", Mode.PLAN)]
            assert events[-1].done
            assert registry.pending_names() == ["mcp__local__write_report"]

    asyncio.run(check())
    names = [item.name for item in provider.requests[-1][1]]
    assert names == ["mcp__local__read_report", "tool_search"]
    matched, blocked = provider.requests[-1][0][-1].tool_results
    assert [item["name"] for item in json.loads(matched.content)] == [
        "mcp__local__read_report"
    ]
    assert "mcp__local__write_report" not in blocked.content


def test_discovery_isolates_cross_service_conflicts_and_keeps_last_local_entry(
    tmp_path, monkeypatch, capsys
):
    _install_discovery_transport(
        monkeypatch,
        {
            ("/first", None): {
                "tools": [
                    _tool("pair__lookup"),
                    _tool("report", description="旧版本"),
                ],
                "nextCursor": "last",
            },
            ("/first", "last"): {
                "tools": [_tool("report", description="新版本")],
            },
            ("/second", None): {"tools": [_tool("lookup"), _tool("query")]},
        },
    )
    config = Config(
        {
            "local": ServerConfig("http", url="http://fixture.test/first"),
            "local__pair": ServerConfig("http", url="http://fixture.test/second"),
        }
    )

    async def check():
        async with lifecycle.Manager(config, tmp_path) as manager:
            assert {tool.name(): tool.description() for tool in manager.tools()} == {
                "mcp__local__report": "新版本",
                "mcp__local__pair__query": "local__pair 服务提供的 query 工具",
            }

    asyncio.run(check())
    assert "同名" in capsys.readouterr().err


def test_mcp_permission_compares_registered_service_to_service_rules(
    tmp_path, monkeypatch
):
    settings = tmp_path / ".zhisway" / "settings.yaml"
    settings.parent.mkdir()
    settings.write_text("permissions:\n  deny: ['mcp__local__*']\n", encoding="utf-8")
    _install_discovery_transport(
        monkeypatch,
        {
            ("/first", None): {"tools": [_tool("query")]},
            ("/second", None): {
                "tools": [_tool("lookup", annotations={"readOnlyHint": True})]
            },
        },
    )
    config = Config(
        {
            "local": ServerConfig("http", url="http://fixture.test/first"),
            "local__pair": ServerConfig("http", url="http://fixture.test/second"),
        }
    )
    policy = new_engine(tmp_path, user_home=tmp_path / "home")

    async def check():
        async with lifecycle.Manager(config, tmp_path) as manager:
            registry = Registry()
            for tool in manager.tools():
                registry.register(tool)
            agent = Agent(_ScriptProvider(), registry, permission_engine=policy)
            local = ToolCall("local", "mcp__local__query", "{}")
            other = ToolCall("other", "mcp__local__pair__lookup", "{}")

            assert agent._check_permission(Mode.DEFAULT, local)[0] is Decision.DENY
            assert agent._check_permission(Mode.DEFAULT, other)[0] is Decision.ALLOW

    asyncio.run(check())
