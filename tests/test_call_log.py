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


def test_jsonl_records_redacted_tool_arguments_and_nested_digest(tmp_path):
    from hashlib import sha256

    from zhisway.llm import ToolCall
    from zhisway.llm.call_log import ModelCallLog

    secret = "已配置的测试密钥"
    logger = ModelCallLog(tmp_path, secrets=(secret,))
    call = logger.begin(provider="mock", protocol="anthropic", model="mock")
    messages = [
        {"role": "user", "content": [{"type": "tool_result", "content": "青禾"}]}
    ]
    expected = sha256(
        json.dumps(messages, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()[:16]
    call.prepared(messages)
    call.record_tool_calls(
        [
            ToolCall(
                "read",
                "read_file",
                json.dumps(
                    {"path": f"notes/{secret}.txt", "offset": 2000, "limit": 50}
                ),
            ),
            ToolCall(
                "write", "write_file", '{"path":"summary.txt","content":"私有写入正文"}'
            ),
            ToolCall("test", "bash", '{"command":"python -m unittest -q"}'),
            ToolCall("command", "bash", '{"command":"echo 未知凭据样本"}'),
            ToolCall(
                "search",
                "grep",
                '{"path":"notes","glob":"*.txt","pattern":"私有搜索值"}',
            ),
            ToolCall("external", "mcp__local__query", '{"token":"外部令牌样本"}'),
            ToolCall("name", secret, "{}"),
            ToolCall("malformed", "read_file", '{"path":"未闭合的原文'),
            ToolCall("non_object", "read_file", '["不是对象的原文"]'),
            ToolCall("number", "read_file", '{"path":"无效数字中的路径","extra":NaN}'),
            ToolCall(
                "oversized",
                "write_file",
                json.dumps({"path": "超长数据中的路径", "content": "x" * (65 * 1024)}),
            ),
            ToolCall("absolute", "read_file", '{"path":"C:/private/secret.txt"}'),
            ToolCall("unicode", "read_file", r'{"path":"\ud800"}'),
        ]
    )
    messages[0]["content"][0]["content"] = "mutated"
    call.finish("success")
    logger.close()
    (path,) = (tmp_path / ".zhisway/logs").glob("*.jsonl")
    raw = path.read_text(encoding="utf-8")
    row = json.loads(raw)
    assert row["messages_digest"] == expected and row["n_messages"] == 1
    assert row["tool_calls"] == [
        {
            "name": "read_file",
            "arguments": {
                "path": "notes/[redacted].txt",
                "offset": "2000",
                "limit": "50",
            },
        },
        {
            "name": "write_file",
            "arguments": {"path": "summary.txt", "content": "[redacted]"},
        },
        {"name": "bash", "arguments": {"command": "python -m unittest -q"}},
        {"name": "bash", "arguments": {"command": "[redacted]"}},
        {
            "name": "grep",
            "arguments": {"path": "notes", "glob": "*.txt", "pattern": "[redacted]"},
        },
        {"name": "mcp__local__query", "arguments": None},
        {"name": "[redacted]", "arguments": None},
        {"name": "read_file", "arguments": None},
        {"name": "read_file", "arguments": None},
        {"name": "read_file", "arguments": None},
        {"name": "write_file", "arguments": None},
        {"name": "read_file", "arguments": {"path": "[redacted]"}},
        {"name": "read_file", "arguments": {"path": "[redacted]"}},
    ]
    for hidden in (
        secret,
        "青禾",
        "mutated",
        "私有写入正文",
        "未知凭据样本",
        "私有搜索值",
        "外部令牌样本",
        "未闭合的原文",
        "不是对象的原文",
        "无效数字中的路径",
        "超长数据中的路径",
        "C:/private/secret.txt",
    ):
        assert hidden not in raw
