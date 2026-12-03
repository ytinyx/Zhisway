import re
from concurrent.futures import ThreadPoolExecutor

import pytest

from zhisway.compact import const
from zhisway.compact.state import (
    AutoCompactTrackingState,
    RecoveryState,
    SessionContext,
)
from zhisway.compact.token import estimate_tokens, usage_anchor
from zhisway.config import ConfigError, _from_dict, effective_context_window
from zhisway.llm import Message, ToolCall, ToolResult, Usage


def test_session_directories_and_recovery_order(tmp_path):
    first = SessionContext.create(tmp_path)
    other = SessionContext.create(tmp_path)
    assert first.spill_dir.is_dir() and other.spill_dir.is_dir()
    assert first.session_id != other.session_id
    assert re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{4}", first.session_id)
    assert (
        SessionContext.open(tmp_path, first.session_id).session_dir
        == first.spill_dir.parent
    )
    with pytest.raises(ValueError):
        SessionContext.open(tmp_path, "../outside")

    state = RecoveryState()
    for index in range(7):
        state.record_file(f"{index}.txt", "\n" + "青禾" * 9000)
    state.record_file("2.txt", "新版", start_line=17)
    latest = state.snapshot()
    assert [item.path for item in latest] == [
        "2.txt",
        "6.txt",
        "5.txt",
        "4.txt",
        "3.txt",
    ]
    assert latest[0].content == "新版"
    assert [item.start_line for item in latest] == [17, 1, 1, 1, 1]
    assert latest[1].content.startswith("\n青禾")
    assert latest[1].content.endswith("\n(content truncated)")
    assert estimate_tokens(0, [Message("user", latest[1].content)], 0) <= 5_000
    with ThreadPoolExecutor(max_workers=2) as workers:
        recording = workers.submit(state.record_file, "2.txt", "再次读取")
        sampled = workers.submit(state.snapshot).result()
        recording.result()
    assert len({item.path for item in sampled}) == len(sampled)


def test_usage_anchor_and_estimation_policies():
    assert usage_anchor(Usage(10, 3, 2, 11)) == 26
    assert usage_anchor(Usage(10, 3, 0, 5, input_includes_cache=True)) == 13
    items = [
        Message("user", "ignored"),
        Message("assistant", "青", tool_calls=[ToolCall("id", "read", "{}")]),
        Message("tool", tool_results=[ToolResult("id", "禾")]),
    ]
    assert estimate_tokens(100, items, 1) == 103
    assert estimate_tokens(4, [], 9) == 4
    assert const.automatic_threshold(100_000) == 67_000
    assert const.summary_input_threshold(100_000) == 77_000


def test_auto_compaction_trips_after_three_consecutive_failures():
    state = AutoCompactTrackingState()
    with ThreadPoolExecutor(max_workers=3) as workers:
        list(workers.map(lambda _: state.record_failure(), range(2)))
        assert not state.tripped()
        workers.submit(state.record_success).result()
        list(workers.map(lambda _: state.record_failure(), range(3)))
    assert state.tripped()


@pytest.mark.parametrize(
    ("protocol", "raw", "expected"),
    [
        ("anthropic", {}, 200_000),
        ("openai", {"context_window": 0}, 128_000),
        ("openai", {"context_window": 100_000}, 100_000),
    ],
)
def test_context_window_compatibility(protocol, raw, expected):
    provider = {
        "name": "Fixture",
        "model": "mock",
        "protocol": protocol,
        "api_key": "placeholder",
    } | raw
    (loaded,) = _from_dict({"providers": [provider]}).providers
    assert effective_context_window(loaded) == expected


@pytest.mark.parametrize("invalid", [True, -1, "100000", 3.5])
def test_context_window_rejects_wrong_type_or_sign(invalid):
    config = {
        "providers": [
            {
                "name": "Fixture",
                "model": "mock",
                "protocol": "openai",
                "api_key": "placeholder",
                "context_window": invalid,
            }
        ]
    }
    with pytest.raises(ConfigError, match="context_window"):
        _from_dict(config)
