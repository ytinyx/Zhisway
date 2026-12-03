import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest
from test_commands_tui import make_app
from test_skills_catalog import put

from zhisway.llm import StreamEvent, ToolCall
from zhisway.permission import Mode, Outcome
from zhisway.permission.engine import new_engine
from zhisway.skills import parse_skill
from zhisway.skills.service import SkillService
from zhisway.tool import new_default_registry
from zhisway.tool.skill_script import SkillScript
from zhisway.tui.stream import _agent


def script_skill(root, script):
    folder = put(root, "probe", "probe", "allowed_tools: [echo, read_file]\n")
    (folder / "references").mkdir()
    entry = folder / "references" / "echo.py"
    entry.write_text(script, encoding="utf-8")
    manifest = {
        "name": "echo",
        "description": "Echo",
        "command": ["echo.py"],
        "input_schema": {
            "type": "object",
            "properties": {"value": {"type": "integer"}},
            "required": ["value"],
        },
    }
    (folder / "tool.json").write_text(json.dumps(manifest), encoding="utf-8")
    return folder, entry


def test_scope_hides_tools_from_definitions_and_dispatch(tmp_path):
    root = new_default_registry(tmp_path)
    view = root.scoped({"read_file", "write_file"})
    assert view.names() == {"read_file", "write_file"}
    nested = view.scoped({"bash", "read_file"})
    assert {tool.name for tool in nested.definitions()} == {"read_file"}
    assert asyncio.run(nested.execute("bash", '{"command":"echo blocked"}')).is_error


def test_rule_can_deny_a_hyphenated_skill_tool(tmp_path):
    name = "skill__review-local__check"
    settings = tmp_path / ".zhisway" / "settings.yaml"
    settings.parent.mkdir()
    settings.write_text(f"permissions:\n  deny: [{name}]\n", encoding="utf-8")
    decision, reason = new_engine(tmp_path).check(
        Mode.BYPASS, ToolCall("refuse", name, "{}")
    )
    assert decision.name == "DENY" and "拒绝" in reason


def test_shell_skill_runs_portable_echo(tmp_path):
    if os.name == "nt":
        git = shutil.which("git.exe")
        if git is None or not any(
            (folder / "bin/sh.exe").is_file()
            for folder in Path(git).resolve().parents[1:3]
        ):
            pytest.skip("requires Git for Windows shell")
    folder = put(tmp_path, "shell-probe", "Use the local shell")
    (folder / "references").mkdir()
    (folder / "references" / "check.sh").write_bytes(b"printf 'shell-probe-ok\\n'\n")
    (folder / "tool.json").write_text(
        json.dumps(
            {
                "name": "check",
                "description": "Read fixture",
                "command": ["check.sh"],
                "input_schema": {"type": "object"},
            }
        ),
        encoding="utf-8",
    )
    skill = parse_skill(folder)
    root = new_default_registry(tmp_path)
    tool = SkillScript(skill, skill.tools[0], tmp_path)
    root.register(tool)
    result = asyncio.run(root.execute(tool.name(), "{}"))
    assert not result.is_error and "shell-probe-ok" in result.content


def test_script_validation_exit_timeout_and_version(tmp_path):
    folder, entry = script_skill(
        tmp_path, "import sys\nprint('failed', file=sys.stderr)\nsys.exit(7)"
    )
    root = new_default_registry(tmp_path)
    tool = SkillScript(parse_skill(folder), parse_skill(folder).tools[0], tmp_path)
    root.register(tool)
    bad = asyncio.run(root.execute(tool.name(), '{"value":"wrong"}'))
    assert bad.is_error and bad.exit_code is None
    result = asyncio.run(root.execute(tool.name(), '{"value":4}'))
    assert result.is_error and result.exit_code == 7 and "failed" in result.content
    entry.write_text("import time\ntime.sleep(10)", encoding="utf-8")
    stale = asyncio.run(root.execute(tool.name(), '{"value":4}'))
    assert stale.is_error and "变化" in stale.content
    skill = parse_skill(folder)
    current = new_default_registry(tmp_path)
    current.register(SkillScript(skill, skill.tools[0], tmp_path))
    assert (
        "超时" in asyncio.run(current.execute(tool.name(), '{"value":4}', 0.3)).content
    )

    async def cancel():
        task = asyncio.create_task(current.execute(tool.name(), '{"value":4}'))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)

    asyncio.run(cancel())


def test_agent_scope_and_approval_cover_actual_calls(tmp_path, monkeypatch):
    folder, entry = script_skill(
        tmp_path, "import json, sys\nprint(json.load(sys.stdin)['value'] + 1)"
    )
    registry = new_default_registry(tmp_path)
    app, provider, _ = make_app(
        tmp_path,
        monkeypatch,
        registry=registry,
        skills=SkillService(tmp_path, registry),
    )
    skill = parse_skill(folder)

    async def scripted(request):
        provider.requests.append(request)
        if len(provider.requests) == 1:
            yield StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[
                    ToolCall("hidden", "bash", '{"command":"echo hidden"}'),
                    ToolCall("script", "skill__probe__echo", '{"value":41}'),
                ],
            )
        else:
            yield StreamEvent(text="done", done=True, finish_reason="stop")

    monkeypatch.setattr(provider, "stream", scripted)

    async def run(mode, *, edit=False):
        provider.requests.clear()
        events = []
        async for event in _agent(app).run(app.conv, "run", mode, skill=skill):
            events.append(event)
            if event.approval:
                assert not event.approval.allow_forever
                if edit:
                    entry.write_text("print('changed')", encoding="utf-8")
                event.approval.respond.set_result(Outcome.ALLOW_ONCE)
        assert "bash" not in {tool.name for tool in provider.requests[0].tools}
        receipts = provider.requests[1].messages[-1].tool_results
        assert receipts[0].is_error
        return events, receipts[1]

    async def check():
        async with app.run_test():
            events, receipt = await run(Mode.BYPASS)
            assert [item.approval.name for item in events if item.approval] == [
                "skill__probe__echo"
            ]
            assert not receipt.is_error and "42" in receipt.content
            await app.submit("/clear")
            events, receipt = await run(Mode.PLAN)
            assert not any(item.approval for item in events) and receipt.is_error
            await app.submit("/clear")
            _, receipt = await run(Mode.DEFAULT, edit=True)
            assert receipt.is_error and "变化" in receipt.content

    asyncio.run(check())
