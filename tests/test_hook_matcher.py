import json

import pytest

from zhisway.llm import ToolCall
from zhisway.permission import Decision, Mode
from zhisway.permission.engine import new_engine
from zhisway.permission.settings import to_rule_set


def test_typed_and_legacy_rules_are_independent(capsys, tmp_path):
    config = tmp_path / ".zhisway"
    config.mkdir()
    (config / "settings.yaml").write_text(
        'permissions:\n  match_syntax: typed\n  allow: ["Bash(=git status)", "Bash(~^npm (install|test)$)", "Bash(~[)"]\n  deny: ["Bash(!~^git)", "Bash(!!=git blocked)"]\n',
        encoding="utf-8",
    )
    engine = new_engine(tmp_path, user_home=tmp_path / "home")
    assert "settings.yaml" in capsys.readouterr().err

    def decision(command):
        return engine.check(
            Mode.DEFAULT, ToolCall("test", "bash", json.dumps({"command": command}))
        )[0]

    assert decision("git status") is Decision.ALLOW
    assert decision("git status -s") is Decision.ASK
    assert decision("git blocked") is Decision.DENY
    assert decision("npm run dev") is Decision.DENY
    legacy = to_rule_set({"permissions": {"allow": ["Bash(=git status)"]}})
    assert legacy.match("Bash", "=git status") is Decision.ALLOW
    assert legacy.match("Bash", "git status") is None
    assert (
        to_rule_set(
            {
                "permissions": {
                    "match_syntax": "typed",
                    "allow": ["Bash(~^npm (install|test)$)"],
                }
            }
        ).match("Bash", "npm test")
        is Decision.ALLOW
    )


def test_typed_regex_does_not_grant_compound_command():
    rules = to_rule_set(
        {
            "permissions": {
                "match_syntax": "typed",
                "allow": ["Bash(~^git)", "Bash(=git status && git diff)"],
            }
        }
    )
    assert rules.match("Bash", "git status && git diff") is Decision.ALLOW
    assert rules.match("Bash", "git status && git log") is None


def test_typed_local_persistence_round_trip(tmp_path):
    directory = tmp_path / ".zhisway"
    directory.mkdir()
    (directory / "settings.local.yaml").write_text(
        "permissions:\n  match_syntax: typed\n", encoding="utf-8"
    )
    engine = new_engine(tmp_path, user_home=tmp_path / "home")
    call = ToolCall("a", "bash", json.dumps({"command": "!local-example"}))
    engine.persist_local_allow(call)
    assert engine.refreshed().check(Mode.DEFAULT, call)[0] is Decision.ALLOW
    assert (
        engine.refreshed().check(
            Mode.DEFAULT, ToolCall("b", "bash", '{"command":"other"}')
        )[0]
        is Decision.ASK
    )


def test_regex_time_limit_is_a_permission_denial(tmp_path):
    from zhisway.permission.matcher import compile_matcher

    with pytest.raises(TimeoutError):
        compile_matcher("regex", "(a+)+$").matches("a" * 30000 + "!")
    project = tmp_path / ".zhisway"
    project.mkdir()
    (project / "settings.yaml").write_text(
        'permissions:\n  match_syntax: typed\n  allow: ["Bash(~(a+)+$)"]\n',
        encoding="utf-8",
    )
    engine = new_engine(tmp_path, user_home=tmp_path / "home")
    assert (
        engine.check(
            Mode.BYPASS,
            ToolCall("a", "bash", json.dumps({"command": "a" * 30000 + "!"})),
        )[0]
        is Decision.DENY
    )
