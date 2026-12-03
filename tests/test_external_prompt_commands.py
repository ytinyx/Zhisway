import asyncio
import sys

from test_commands_tui import displayed, make_app

from zhisway.mcp import Config, ServerConfig
from zhisway.mcp.manager import Manager
from zhisway.skills.service import SkillService
from zhisway.tool import new_default_registry


def write_command(root, name, contents):
    path = root / ".zhisway" / "commands" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents, encoding="utf-8")
    return path


def test_markdown_precedence_literal_arguments_and_reload(tmp_path, monkeypatch):
    home = tmp_path / "home"
    write_command(home, "git/log.md", "USER TEMPLATE")
    path = write_command(
        tmp_path,
        "git/log.md",
        "---\ndescription: Inspect log\naliases: [history]\nargument_hint: <branch>\n---\nPROJECT $ARGUMENTS",
    )
    write_command(tmp_path, "help.md", "DO NOT SHADOW")
    registry = new_default_registry(tmp_path)
    app, provider, _ = make_app(
        tmp_path,
        monkeypatch,
        registry=registry,
        skills=SkillService(tmp_path, registry, user_home=home),
    )

    async def check():
        async with app.run_test():
            assert app._commands.lookup("history").name == "git:log"
            assert app._commands.complete("git:")[0].name == "git:log"
            await app.submit(r"/history text\path $ARGUMENTS")
            await asyncio.wait_for(app._stream_task, 3)
            assert (
                provider.requests[-1]
                .messages[-1]
                .content.endswith(r"PROJECT text\path $ARGUMENTS")
            )
            path.unlink()
            await app.submit("/skill reload")
            assert app._commands.lookup("history") is None
            await app.submit("/git:log")
            await asyncio.wait_for(app._stream_task, 3)
            assert "USER TEMPLATE" in provider.requests[-1].messages[-1].content

    asyncio.run(check())


def test_mcp_stdio_prompt_discovery_fetch_and_refresh(tmp_path, monkeypatch):
    script = tmp_path / "prompt_server.py"
    marker = tmp_path / "get_marker.txt"
    script.write_text(
        "from pathlib import Path\n"
        "from mcp.server.fastmcp import FastMCP\n"
        "app = FastMCP('prompt fixture')\n"
        "@app.prompt()\n"
        "def release_notes(topic: str) -> str:\n"
        f"    Path({str(marker)!r}).write_text(topic, encoding='utf-8')\n"
        "    return 'MCP-FIXTURE ' + topic\n"
        "app.run()\n",
        encoding="utf-8",
    )
    config = Config(
        {"docs": ServerConfig("stdio", command=sys.executable, args=[str(script)])}
    )

    async def check():
        async with Manager(config, tmp_path) as manager:
            registry = new_default_registry(tmp_path)
            app, provider, _ = make_app(
                tmp_path,
                monkeypatch,
                registry=registry,
                skills=SkillService(tmp_path, registry),
                mcp_manager=manager,
            )
            async with app.run_test():
                await app.submit("/help mcp:docs:release-notes")
                assert "topic" in displayed(app) and not marker.exists()
                await app.submit("/mcp:docs:release-notes")
                assert not marker.exists() and not provider.requests
                await app.submit("/mcp:docs:release-notes SQLite migration")
                await asyncio.wait_for(app._stream_task, 4)
                assert marker.read_text() == "SQLite migration"
                assert (
                    "MCP-FIXTURE SQLite migration"
                    in provider.requests[-1].messages[-1].content
                )
                manager._servers["docs"].connection.close()
                await app.submit("/help")
                assert app._commands.lookup("mcp:docs:release-notes") is None
                await app.submit("/skill reload")
                assert app._commands.lookup("mcp:docs:release-notes") is not None

    asyncio.run(check())
