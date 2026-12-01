import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_agent import _ScriptProvider

from zhisway.agent import Agent
from zhisway.conversation import Conversation
from zhisway.llm import StreamEvent, ToolCall
from zhisway.permission import Decision, Mode, Outcome
from zhisway.permission.engine import new_engine
from zhisway.permission.persist import store_allow
from zhisway.permission.settings import load_settings
from zhisway.tool import new_default_registry


def scenario(root, call, decide, secrets=()):
    provider = _ScriptProvider(
        [StreamEvent(done=True, finish_reason="tool_calls", tool_calls=[call])],
        [StreamEvent(text="收到"), StreamEvent(done=True)],
    )
    conv = Conversation()

    async def run():
        agent = Agent(
            provider,
            new_default_registry(root),
            secrets=secrets,
            permission_engine=new_engine(root, user_home=root / "home"),
        )
        async for event in agent.run(conv, "执行验收"):
            if event.approval:
                event.approval.respond.set_result(decide(event.approval))

    asyncio.run(run())
    return conv.messages()[-2].tool_results[0]


def test_approval_is_bound_to_the_verified_file(tmp_path, monkeypatch):
    from zhisway.permission import engine

    original = engine.project_target
    proposed = "first.txt"

    def resolver(root, path):
        return proposed if path == "requested.txt" else original(root, path)

    monkeypatch.setattr(engine, "project_target", resolver)
    call = ToolCall("id", "write_file", '{"path":"requested.txt","content":"青禾"}')

    def approve(event):
        nonlocal proposed
        proposed = "second.txt"
        return Outcome.ALLOW_FOREVER

    result = scenario(tmp_path, call, approve)
    assert result.is_error
    assert not list(tmp_path.glob("*.txt"))
    assert not (tmp_path / ".zhisway/settings.local.yaml").exists()


@pytest.mark.parametrize(
    ("name", "path", "options", "expected"),
    [
        ("read_file", "notes/sample.txt", {"offset": 1, "limit": 1}, "青禾"),
        ("glob", "notes", {"pattern": "*.txt"}, "sample.txt"),
        ("grep", "notes", {"pattern": "青禾", "glob": "*.txt"}, "sample.txt:2:青禾"),
    ],
)
def test_read_only_approval_shows_canonical_target(
    tmp_path, name, path, options, expected
):
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "sample.txt").write_text("开头\n青禾", encoding="utf-8")
    settings = tmp_path / ".zhisway/settings.yaml"
    settings.parent.mkdir()
    settings.write_text(
        "permissions:\n  ask: ['Read(notes/sample.txt)', 'Glob(notes)', 'Grep(notes)']\n",
        encoding="utf-8",
    )
    call = ToolCall("id", name, json.dumps({"path": str(tmp_path / path), **options}))
    approved = []

    def approve(request):
        approved.append(json.loads(request.details))
        return Outcome.ALLOW_ONCE

    result = scenario(tmp_path, call, approve)

    assert approved == [{"path": path, **options}]
    assert not result.is_error and expected in result.content


def test_approval_contains_complete_masked_arguments(tmp_path):
    value = "x" * 300 + "结尾青禾-test-fixture-key"
    call = ToolCall(
        "id", "write_file", json.dumps({"path": "notes.txt", "content": value})
    )
    observed = []

    def reject(request):
        observed.append(request.details)
        return Outcome.DENY_ONCE

    result = scenario(tmp_path, call, reject, ("test-fixture-key",))
    assert result.is_error
    assert "结尾青禾-[redacted]" in observed[0]
    assert "test-fixture-key" not in observed[0]
    assert "notes.txt" in observed[0]


def test_missing_write_content_never_creates_an_approval_rule(tmp_path):
    call = ToolCall("id", "write_file", '{"path":"notes.txt"}')
    asked = []

    def approve(request):
        asked.append(request)
        return Outcome.ALLOW_FOREVER

    result = scenario(tmp_path, call, approve)
    assert result.is_error and "content" in result.content
    assert not asked
    assert not (tmp_path / ".zhisway/settings.local.yaml").exists()


def test_separate_concurrent_permission_updates_do_not_lose_rules(
    tmp_path, monkeypatch
):
    import time

    from zhisway.permission import persist

    def read_with_delay(path):
        value = load_settings(path)
        time.sleep(0.1)
        return value

    monkeypatch.setattr(persist, "load_settings", read_with_delay)
    target = tmp_path / ".zhisway/settings.local.yaml"
    with ThreadPoolExecutor(max_workers=2) as workers:
        requests = [
            workers.submit(store_allow, target, rule)
            for rule in ("Write(first.txt)", "Write(second.txt)")
        ]
        for request in requests:
            request.result()
    assert set(load_settings(target)["permissions"]["allow"]) == {
        "Write(first.txt)",
        "Write(second.txt)",
    }


def test_configuration_target_is_protected_through_an_internal_link(tmp_path):
    settings = tmp_path / "rules.yaml"
    settings.write_text("permissions: {}", encoding="utf-8")
    pointer = tmp_path / ".zhisway/settings.yaml"
    pointer.parent.mkdir()
    try:
        pointer.symlink_to(settings)
    except OSError:
        pytest.skip("环境不允许创建符号链接")
    action = ToolCall("id", "write_file", '{"path":"rules.yaml","content":"fixture"}')
    engine = new_engine(tmp_path, user_home=tmp_path / "home")
    assert engine.check(Mode.BYPASS, action)[0] is Decision.DENY
