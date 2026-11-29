from concurrent.futures import ThreadPoolExecutor

from zhisway.compact.layer1 import offload_and_snip
from zhisway.compact.state import ContentReplacementState, SessionContext
from zhisway.llm import Message, ToolResult


def tool_results(*results):
    return [Message("tool", tool_results=list(results))]


def test_single_budget_uses_utf8_and_replays_same_preview(tmp_path):
    session = SessionContext.create(tmp_path)
    state = ContentReplacementState()
    original = ("青禾" * 600 + "\n") * 15
    msg = tool_results(ToolResult("call_q", original, True))
    first = offload_and_snip(msg, state, session)[0].tool_results[0]
    path = session.spill_dir / "call_q"
    written = path.stat().st_mtime_ns
    now = offload_and_snip(msg, state, session)[0].tool_results[0]
    assert first.content is now.content and first.is_error
    assert path.read_text(encoding="utf-8") == original
    assert path.stat().st_mtime_ns == written
    assert str(len(original.encode())) in first.content
    assert "read_file" in first.content
    head = first.content.split("\n\n", 1)[1]
    assert len(head.encode()) <= 2048 and len(head.splitlines()) <= 20
    assert ".zhisway/sessions/" in first.content
    assert msg[0].tool_results[0].content == original


def test_aggregate_spills_largest_remaining_only_and_freezes_kept(tmp_path):
    session = SessionContext.create(tmp_path)
    state = ContentReplacementState()
    extra = ToolResult("old", "o" * 45_000)
    offload_and_snip(tool_results(extra), state, session)
    parts = [extra, ToolResult("maximum", "x" * 49_000)]
    parts += [ToolResult(f"part_{i}", "s" * 47_000) for i in range(4)]
    parts += [ToolResult("single", "a" * 60_000)]
    out = offload_and_snip(tool_results(*parts), state, session)[0].tool_results
    assert {path.name for path in session.spill_dir.iterdir()} == {
        "maximum",
        "single",
    }
    assert out[0].content == extra.content
    assert out[3].content == parts[3].content


def test_write_failure_can_retry_and_bad_id_stays_in_memory(tmp_path, monkeypatch):
    from zhisway.compact import layer1

    session = SessionContext.create(tmp_path)
    state = ContentReplacementState()
    original = "a" * 51_000
    msg = tool_results(ToolResult("retry_id", original), ToolResult("bad:id", original))

    def fail(*args):
        raise OSError

    with monkeypatch.context() as patched:
        patched.setattr(layer1, "spill_single", fail)
        first = offload_and_snip(msg, state, session)[0].tool_results
        assert [item.content for item in first] == [original, original]
    now = offload_and_snip(msg, state, session)[0].tool_results
    assert "read_file" in now[0].content and now[1].content == original


def test_concurrent_spill_is_idempotent(tmp_path):
    session = SessionContext.create(tmp_path)
    state = ContentReplacementState()
    messages = tool_results(ToolResult("id", "a" * 51_000))
    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = [
            job.result()
            for job in [
                workers.submit(offload_and_snip, messages, state, session)
                for _ in range(2)
            ]
        ]
    assert first[0].tool_results[0].content is second[0].tool_results[0].content
    assert [path.name for path in session.spill_dir.iterdir()] == ["id"]
