import json
from datetime import datetime


def test_jsonl_schema_and_timing(tmp_path, monkeypatch):
    from zhisway.llm import call_log

    readings = iter((0.0, 0.005, 0.350, 2.0))
    monkeypatch.setattr(call_log, "perf_counter", lambda: next(readings))
    fence = chr(96) * 3
    messages = [
        {"role": "system", "content": "你是 Zhisway 编程助手。"},
        {"role": "user", "content": "用 Python 打印青禾，请用代码块回答。"},
        {"role": "assistant", "content": fence + 'python\nprint("青禾")\n' + fence},
        {"role": "user", "content": "刚才打印了什么？"},
    ]
    logs = tmp_path / ".zhisway" / "logs"
    logger = call_log.ModelCallLog(tmp_path)
    assert not logs.exists()
    call = logger.begin(provider="本地测试", protocol="openai", model="example-chat")
    call.prepared(messages)
    messages[-1]["content"] = "准备请求之后的变化"
    call.on_text()
    call.on_text()
    call.add_usage(80, 67, complete=True)
    call.finish("success")
    call.finish("cancelled")
    logger.close()

    (path,) = logs.glob("model-calls-*.jsonl")
    (line,) = path.read_text(encoding="utf-8").splitlines()
    row = json.loads(line)
    assert list(row)[:8] == [
        "time",
        "provider",
        "model",
        "messages_digest",
        "n_messages",
        "tool_calls",
        "tokens",
        "latency_ms",
    ]
    timestamp = datetime.fromisoformat(row["time"])
    assert timestamp.utcoffset() is not None and timestamp.microsecond == 0
    assert (row["provider"], row["protocol"], row["model"]) == (
        "本地测试",
        "openai",
        "example-chat",
    )
    assert row["n_messages"] == 4
    assert row["messages_digest"] == "c7169751e088b7ae"
    assert "青禾" not in line and "准备请求之后的变化" not in line
    assert row["tool_calls"] == [] and row["status"] == "success"
    assert row["tokens"] == {"prompt_tokens": 80, "completion_tokens": 67}
    assert (row["prepare_ms"], row["first_text_ms"], row["latency_ms"]) == (
        5,
        350,
        2000,
    )
    assert row["usage_complete"] and row["output_tokens_per_second"] == 33.5
    assert row["error_type"] is None and row["error_stage"] is None


def test_incomplete_usage_and_failure_phase(tmp_path):
    from zhisway.llm.call_log import ModelCallLog

    logger = ModelCallLog(tmp_path)
    model = {"provider": "本地测试", "protocol": "anthropic", "model": "example"}
    messages = [{"role": "user", "content": "测试用消息"}]

    unprepared = logger.begin(**model)
    unprepared.finish("failed", error_type="request")

    waiting = logger.begin(**model)
    waiting.prepared(messages)
    waiting.finish("failed", error_type="rate_limit")

    active = logger.begin(**model)
    active.prepared(messages)
    active.add_usage(42, 9)
    active.add_usage(None, -1)
    active.on_text()
    active.finish("cancelled")
    logger.close()

    (path,) = (tmp_path / ".zhisway" / "logs").glob("model-calls-*.jsonl")
    early, limited, cancelled = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert early["error_stage"] == "prepare"
    assert (
        early["n_messages"] is early["messages_digest"] is early["prepare_ms"] is None
    )
    assert limited["error_stage"] == "waiting"
    assert limited["error_type"] == "rate_limit" and limited["status"] == "failed"
    assert limited["first_text_ms"] is None
    assert limited["tokens"] == {"prompt_tokens": None, "completion_tokens": None}
    assert (
        cancelled["error_stage"] == "streaming" and cancelled["status"] == "cancelled"
    )
    assert cancelled["first_text_ms"] is not None
    assert cancelled["tokens"] == {"prompt_tokens": 42, "completion_tokens": 9}
    assert not cancelled["usage_complete"]
    assert cancelled["output_tokens_per_second"] is None


def test_logs_are_one_file_per_run(tmp_path):
    from zhisway.llm.call_log import ModelCallLog

    for model in ("first-run", "second-run"):
        logger = ModelCallLog(tmp_path)
        for question in ("首问", "追问"):
            call = logger.begin(provider="测试", protocol="openai", model=model)
            call.prepared([{"role": "user", "content": question}])
            call.finish("success")
        logger.close()

    paths = sorted((tmp_path / ".zhisway" / "logs").glob("model-calls-*.jsonl"))
    assert len(paths) == 2
    models = set()
    for path in paths:
        first, second = [
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
        ]
        assert first["model"] == second["model"]
        assert first["messages_digest"] != second["messages_digest"]
        models.add(first["model"])
    assert models == {"first-run", "second-run"}


def test_jsonl_records_tool_names_and_nested_digest(tmp_path):
    from hashlib import sha256

    from zhisway.llm.call_log import ModelCallLog

    secret = "stage02-placeholder-key"
    logger = ModelCallLog(tmp_path, secrets=(secret,))
    call = logger.begin(provider="mock", protocol="anthropic", model="mock")
    messages = [
        {"role": "user", "content": [{"type": "tool_result", "content": "青禾"}]}
    ]
    expected = sha256(
        json.dumps(messages, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()[:16]
    call.prepared(messages)
    call.record_tool_calls(["read_file", secret, "read_file"])
    messages[0]["content"][0]["content"] = "mutated"
    call.finish("success")
    logger.close()
    (path,) = (tmp_path / ".zhisway/logs").glob("*.jsonl")
    raw = path.read_text(encoding="utf-8")
    row = json.loads(raw)
    assert row["messages_digest"] == expected and row["n_messages"] == 1
    assert row["tool_calls"][::2] == ["read_file", "read_file"]
    assert secret not in raw and "青禾" not in raw and "mutated" not in raw
