from pathlib import Path

import yaml

from zhisway.hooks.engine import HookEngine
from zhisway.hooks.events import Event, http_payload, make_payload
from zhisway.hooks.loader import load_hooks
from zhisway.hooks.trust import HookTrust
from zhisway.permission.sandbox import is_protected_setting


def put(root: Path, rules):
    path = root / ".zhisway/hooks.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"hooks": rules}), encoding="utf-8")
    return path


def rule(name, event="SessionStart", **fields):
    return {
        "name": name,
        "event": event,
        "action": {"type": "prompt", "text": name},
        **fields,
    }


def test_two_sources_and_bad_rows_do_not_hide_valid_rules(tmp_path, capsys):
    home, root = tmp_path / "home", tmp_path / "root"
    put(home, [rule("keep"), None])
    put(
        root,
        [
            rule("keep"),
            rule("unknown", "UnknownEvent"),
            rule("blocking", "PreToolUse", **{"async": True}),
            rule("blocking-input", "UserPromptSubmit", **{"async": True}),
            rule("mixed", **{"if": {"all_of": [], "any_of": []}}),
            rule(
                "second",
                "PostToolUse",
                **{
                    "if": {
                        "all_of": [
                            {
                                "field": "tool_input.path",
                                "match": {"type": "glob", "value": "**/*.py"},
                            },
                            {
                                "field": "is_error",
                                "match": {"type": "exact", "value": False},
                            },
                        ]
                    }
                },
            ),
            rule(
                "either",
                "PreToolUse",
                **{
                    "if": {
                        "any_of": [
                            {
                                "field": "tool_name",
                                "match": {"type": "exact", "value": "read_file"},
                            },
                            {
                                "field": "tool_input.path",
                                "match": {"type": "exact", "value": "a.py"},
                            },
                        ]
                    }
                },
            ),
        ],
    )
    config = load_hooks(root, home=home)
    assert [entry.name for entry in config.rules] == ["keep", "second", "either"]
    assert len(config.sources) == 2
    message = capsys.readouterr().err
    assert all(
        name in message
        for name in ("keep", "unknown", "blocking", "blocking-input", "mixed")
    )
    active = config.rules[1].condition
    assert active.matches({"tool_input": {"path": "a.py"}, "is_error": False})
    assert not active.matches({"tool_input": {"path": "a.py"}})
    assert not active.matches({"tool_input": {"path": "a.log"}, "is_error": False})
    either = config.rules[-1].condition
    assert either.matches({"tool_name": "read_file"})
    assert either.matches({"tool_input": {"path": "a.py"}})
    assert not either.matches({"tool_name": "write_file"})


def test_fingerprint_authorizes_only_loaded_root_and_version(tmp_path):
    home, root, other = (tmp_path / name for name in ("home", "root", "other"))
    rows = [rule("test", action={"type": "shell", "command": "echo fixture"})]
    path = put(root, rows)
    put(other, rows)
    config, other_config = load_hooks(root, home=home), load_hooks(other, home=home)
    trust = HookTrust(home)
    assert not trust.authorized(config)
    # A worktree file cannot supply this machine's approval.
    (root / ".zhisway/hook-trust.yaml").write_text("trusted: true", encoding="utf-8")
    assert not trust.authorized(config)
    trust.grant(config)
    assert trust.authorized(config) and not trust.authorized(other_config)
    assert HookTrust(home).authorized(config)
    path.write_text("hooks: []", encoding="utf-8")
    assert not trust.authorized(config)
    trust.revoke(config)
    assert not trust.authorized(config)
    assert is_protected_setting(root, ".zhisway/hooks.yaml")


def test_approval_preview_keeps_the_end_of_a_long_command_and_masks_secrets(tmp_path):
    shell = "echo " + "x" * 2200 + "\necho PRIVATE-HEADER"
    put(
        tmp_path,
        [
            rule("long", action={"type": "shell", "command": shell}),
            rule(
                "web",
                action={
                    "type": "http",
                    "url": "http://127.0.0.1/check?key=PRIVATE-QUERY",
                    "headers": {"X-Auth-Token": "PRIVATE-HEADER"},
                },
            ),
        ],
    )
    preview = HookEngine.load(tmp_path, home=tmp_path / "home").approval_details()
    assert "x" * 2200 + "\necho " in preview
    assert "PRIVATE-HEADER" not in preview and "PRIVATE-QUERY" not in preview


def test_http_projection_never_implicitly_includes_prompt_or_arguments(tmp_path):
    data = make_payload(
        Event.PRE_TOOL_USE,
        "fixture",
        tmp_path,
        "default",
        ("private-key",),
        tool_name="write_file",
        tool_call_id="t1",
        tool_input={
            "path": "release.py",
            "token": "private-key",
            "content": "private-key",
        },
        prompt="private-key",
    )
    assert len(Event) == 11
    assert data["tool_input"]["content"] != "private-key"
    default = http_payload(data)
    assert default == {
        "event": "PreToolUse",
        "session_id": "fixture",
        "mode": "default",
        "tool_name": "write_file",
        "tool_call_id": "t1",
    }
    assert http_payload(data, ("tool_input.path",))["tool_input"] == {
        "path": "release.py"
    }
