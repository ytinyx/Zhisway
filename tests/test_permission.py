import json

import pytest

from zhisway.llm import ToolCall
from zhisway.permission import Decision, Mode, parse_mode
from zhisway.permission.engine import new_engine
from zhisway.permission.settings import SettingsError


def call(tool, **arguments):
    return ToolCall("id", tool, json.dumps(arguments, ensure_ascii=False))


def checked(engine, mode, tool, **arguments):
    return engine.check(mode, call(tool, **arguments))[0]


def put(path, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


def test_ask_rule_requires_confirmation_before_mode_fallback(tmp_path):
    put(
        tmp_path / ".zhisway/settings.yaml",
        "permissions:\n"
        "  allow: ['Read(notes/**)']\n"
        "  ask: ['Read(notes/review/**)']\n"
        "  deny: ['Read(notes/review/private.txt)']\n",
    )
    engine = new_engine(tmp_path, user_home=tmp_path / "user")
    assert (
        checked(engine, Mode.BYPASS, "read_file", path="notes/review/report.txt")
        is Decision.ASK
    )
    assert (
        checked(engine, Mode.BYPASS, "read_file", path="notes/review/private.txt")
        is Decision.DENY
    )
    assert (
        checked(engine, Mode.BYPASS, "read_file", path="notes/public.txt")
        is Decision.ALLOW
    )


def test_permanent_allow_keeps_explicit_local_ask_rule(tmp_path):
    engine = new_engine(tmp_path, user_home=tmp_path / "user")
    source = "permissions:\n  ask: ['Read(notes.txt)']\n"
    put(engine.local_path, source)
    with pytest.raises(SettingsError, match="本机规则"):
        engine.persist_local_allow(call("read_file", path="notes.txt"))
    assert engine.local_path.read_text(encoding="utf-8") == source


def test_modes_hard_blocks_and_safe_defaults(tmp_path):
    engine = new_engine(tmp_path, user_home=tmp_path / "user")
    assert parse_mode("ACCEPTEDITS") == (Mode.ACCEPT_EDITS, True)
    assert parse_mode("wrong") == (Mode.DEFAULT, False)
    for mode in Mode:
        assert checked(engine, mode, "bash", command="rm -rf /") is Decision.DENY
        assert (
            checked(engine, mode, "read_file", path="../outside.txt") is Decision.DENY
        )
        assert (
            checked(
                engine,
                mode,
                "write_file",
                path=".zhisway/settings.local.yaml",
                content="x",
            )
            is Decision.DENY
        )
        assert (
            checked(engine, mode, "glob", path=".", pattern="../*.txt") is Decision.DENY
        )
        assert (
            checked(engine, mode, "read_file", path="notes/qinghe.txt")
            is Decision.ALLOW
        )
        assert checked(engine, mode, "unknown") is not Decision.ALLOW
        assert checked(engine, mode, "bash") is not Decision.ALLOW
    assert (
        checked(
            engine, Mode.DEFAULT, "write_file", path="new/deep/file.txt", content="x"
        )
        is Decision.ASK
    )
    assert (
        checked(
            engine,
            Mode.ACCEPT_EDITS,
            "write_file",
            path="new/deep/file.txt",
            content="x",
        )
        is Decision.ALLOW
    )
    assert (
        checked(engine, Mode.ACCEPT_EDITS, "bash", command="pytest -q") is Decision.ASK
    )
    assert checked(engine, Mode.BYPASS, "bash", command="pytest -q") is Decision.ALLOW
    assert (
        checked(engine, Mode.PLAN, "edit_file", path="new/deep/file.txt")
        is Decision.ASK
    )
    assert (
        engine.check(Mode.BYPASS, ToolCall("bad", "read_file", "{"), True)[0]
        is Decision.DENY
    )


def test_rules_priorities_degrade_and_keep_boundaries(tmp_path):
    user = tmp_path / "user"
    put(
        user / ".zhisway/settings.yaml",
        "default_mode: bypassPermissions\npermissions:\n  allow: ['Write(docs/**)']\n",
    )
    put(
        tmp_path / ".zhisway/settings.yaml",
        "defaultMode: acceptEdits\npermissions:\n"
        "  allow: ['Bash(git *)', 'Write(src/**)', 'Write(src/*.txt)']\n"
        "  deny: ['Bash(git push)', 'Write(docs/a.txt)']\n",
    )
    put(
        tmp_path / ".zhisway/settings.local.yaml",
        "default_mode: plan\npermissions:\n  allow: ['Write(docs/a.txt)']\n",
    )
    engine = new_engine(tmp_path, user_home=user)
    assert engine.start_mode is Mode.PLAN
    assert checked(engine, Mode.DEFAULT, "bash", command="git status") is Decision.ALLOW
    assert checked(engine, Mode.DEFAULT, "bash", command="git push") is Decision.DENY
    assert (
        checked(engine, Mode.DEFAULT, "bash", command="git status && echo Qinghe")
        is Decision.ASK
    )
    assert (
        checked(engine, Mode.DEFAULT, "write_file", path="src/deep/a.txt")
        is Decision.ALLOW
    )
    assert (
        checked(engine, Mode.DEFAULT, "write_file", path="docs/a.txt") is Decision.ALLOW
    )
    put(tmp_path / ".zhisway/settings.local.yaml", "broken: [")
    degraded = new_engine(tmp_path, user_home=user)
    assert degraded.start_mode is Mode.ACCEPT_EDITS
    assert (
        checked(degraded, Mode.DEFAULT, "write_file", path="docs/a.txt")
        is Decision.DENY
    )
    assert (
        checked(degraded, Mode.DEFAULT, "write_file", path="docs/another.txt")
        is Decision.ALLOW
    )


def test_permanent_rules_are_exact_and_reloaded(tmp_path):
    action = call("bash", command="echo Qinghe*")
    engine = new_engine(tmp_path, user_home=tmp_path / "home")
    assert engine.check(Mode.DEFAULT, action)[0] is Decision.ASK
    engine.persist_local_allow(action)
    engine.persist_local_allow(action)
    again = new_engine(tmp_path, user_home=tmp_path / "home")
    assert again.check(Mode.DEFAULT, action)[0] is Decision.ALLOW
    assert checked(again, Mode.DEFAULT, "bash", command="echo Qinghe2") is Decision.ASK
    assert (tmp_path / ".zhisway/settings.local.yaml").read_text(
        encoding="utf-8"
    ).count("Qinghe") == 1


def test_search_ignores_link_to_files_outside_project(tmp_path):
    import asyncio

    import pytest

    from zhisway.tool import new_default_registry

    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "note.txt").write_text("外部青禾", encoding="utf-8")
    (root / "inside.txt").write_text("内部青禾", encoding="utf-8")
    try:
        (root / "alias").symlink_to(outside, target_is_directory=True)
        (root / "alias.txt").symlink_to(outside / "note.txt")
    except OSError:
        pytest.skip("环境不允许创建符号链接")
    registry = new_default_registry(root)
    result = asyncio.run(
        registry.execute("grep", '{"pattern":"青禾","glob":"**/*.txt"}')
    )
    assert "内部青禾" in result.content and "外部青禾" not in result.content
    linked = asyncio.run(registry.execute("glob", '{"pattern":"alias/*.txt"}'))
    assert linked.content == "无匹配"


def test_mcp_rules_match_only_the_registered_service(tmp_path):
    put(
        tmp_path / ".zhisway/settings.yaml",
        "permissions:\n"
        "  allow: ['mcp__qing-he__*']\n"
        "  deny: ['mcp__qing-he__restricted']\n",
    )
    engine = new_engine(tmp_path, user_home=tmp_path / "home")
    safe = call("mcp__qing-he__lookup")
    blocked = call("mcp__qing-he__restricted")
    other = call("mcp__other__lookup")
    assert engine.check(Mode.DEFAULT, safe)[0] is Decision.ASK
    assert engine.check(Mode.DEFAULT, safe, mcp_server="qing-he")[0] is Decision.ALLOW
    assert engine.check(Mode.BYPASS, blocked, mcp_server="qing-he")[0] is Decision.DENY
    assert engine.check(Mode.DEFAULT, other, mcp_server="other")[0] is Decision.ASK
    engine.persist_local_allow(other, mcp_server="other")
    reloaded = new_engine(tmp_path, user_home=tmp_path / "home")
    assert reloaded.check(Mode.DEFAULT, other, mcp_server="other")[0] is Decision.ALLOW
    assert "(server=" not in engine.local_path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("tool_name", "origin", "different_origin"),
    [
        ("mcp__records__notes__list", "records", "records__notes"),
        ("mcp__records___list", "records_", "records"),
    ],
)
def test_ambiguous_mcp_permanent_rule_is_bound_to_original_service(
    tmp_path, tool_name, origin, different_origin
):
    engine = new_engine(tmp_path, user_home=tmp_path / "home")
    action = call(tool_name)
    engine.persist_local_allow(action, mcp_server=origin)

    reloaded = new_engine(tmp_path, user_home=tmp_path / "home")
    assert f"{tool_name}(server={origin})" in engine.local_path.read_text(
        encoding="utf-8"
    )
    assert reloaded.check(Mode.DEFAULT, action, mcp_server=origin)[0] is Decision.ALLOW
    assert (
        reloaded.check(Mode.DEFAULT, action, mcp_server=different_origin)[0]
        is Decision.ASK
    )


@pytest.mark.parametrize(
    ("effect", "decision"), [("allow", Decision.ASK), ("deny", Decision.DENY)]
)
def test_ambiguous_legacy_mcp_rule_preserves_only_denial(tmp_path, effect, decision):
    name = "mcp__records__notes__list"
    put(
        tmp_path / ".zhisway" / "settings.local.yaml",
        f"permissions:\n  {effect}: ['{name}']\n",
    )
    engine = new_engine(tmp_path, user_home=tmp_path / "home")
    action = call(name)

    assert engine.check(Mode.DEFAULT, action, mcp_server="records")[0] is decision
    assert (
        engine.check(Mode.DEFAULT, action, mcp_server="records__notes")[0] is decision
    )
