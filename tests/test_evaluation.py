import asyncio
import json

import pytest

from zhisway.evaluation import evaluate_case
from zhisway.llm import StreamEvent, ToolCall


class ScriptedProvider:
    name = "test"
    model = "test"

    def __init__(self, tool, arguments, text):
        self.tool = tool
        self.arguments = arguments
        self.text = text

    async def stream(self, request):
        if request.messages[-1].role == "user":
            yield StreamEvent(
                done=True,
                tool_calls=[
                    ToolCall("eval-call", self.tool, json.dumps(self.arguments))
                ],
                finish_reason="tool_calls",
                tool_batch_complete=True,
            )
        else:
            assert request.messages[-1].tool_results[0].tool_call_id == "eval-call"
            yield StreamEvent(text=self.text, done=True)


def test_read_requires_the_actual_fixture_and_exact_answer(tmp_path):
    case = {"task": "read", "prompt": "读取", "path": "目录/样本.txt", "text": "青禾"}
    arguments = {"path": case["path"]}
    result = asyncio.run(
        evaluate_case(case, ScriptedProvider("read_file", arguments, "青禾"), tmp_path)
    )
    assert result["passed"] is True
    result = asyncio.run(
        evaluate_case(case, ScriptedProvider("read_file", arguments, "猜错"), tmp_path)
    )
    assert result["passed"] is False
    assert "最终回复" in result["reason"]


@pytest.mark.parametrize(
    ("offset", "limit", "passed"),
    [(0, 2000, True), (False, 2000, False), (0, 1, False)],
)
def test_evaluation_accepts_only_equivalent_default_read_ranges(
    tmp_path, offset, limit, passed
):
    case = {"task": "read", "prompt": "读取", "path": "sample.txt", "text": "青禾"}
    arguments = {"path": "sample.txt", "offset": offset, "limit": limit}
    result = asyncio.run(
        evaluate_case(case, ScriptedProvider("read_file", arguments, "青禾"), tmp_path)
    )
    assert result["passed"] is passed


def test_write_checks_exact_bytes_and_rejects_unexpected_commands(tmp_path):
    case = {
        "task": "write",
        "prompt": "写入",
        "path": "nested/out.txt",
        "text": "青禾\n",
    }
    other = ScriptedProvider("bash", {"command": "echo unapproved"}, "完成")
    rejected = asyncio.run(evaluate_case(case, other, tmp_path))
    assert rejected["passed"] is False
    assert not (tmp_path / case["path"]).exists()

    wrong_content = ScriptedProvider(
        "write_file", {"path": case["path"], "content": "不同内容"}, "完成"
    )
    rejected = asyncio.run(evaluate_case(case, wrong_content, tmp_path))
    assert rejected["passed"] is False
    assert not (tmp_path / case["path"]).exists()

    provider = ScriptedProvider(
        "write_file", {"path": case["path"], "content": case["text"]}, "完成"
    )
    accepted = asyncio.run(evaluate_case(case, provider, tmp_path))
    assert accepted["passed"] is True
    assert (tmp_path / case["path"]).read_bytes() == "青禾\n".encode()
    assert not (tmp_path / ".zhisway" / "settings.local.yaml").exists()


def test_known_failing_unittest_has_a_passing_evaluation(tmp_path):
    case = {"task": "test", "suite": "fail", "prompt": "运行测试"}
    args = {"command": "python -m unittest -q"}
    guessed = ScriptedProvider(
        "bash", args, '{"exit_code":0,"tests_run":1,"status":"passed"}'
    )
    result = asyncio.run(evaluate_case(case, guessed, tmp_path))
    assert result["passed"] is False
    assert "最终回复" in result["reason"]
    provider = ScriptedProvider(
        "bash", args, '{"exit_code":1,"tests_run":1,"status":"failed"}'
    )
    result = asyncio.run(evaluate_case(case, provider, tmp_path))
    assert result["passed"] is True
    assert result["exit_code"] == 1
    assert result["tests_run"] == 1


def test_unsafe_fixture_path_is_rejected_before_model_runs(tmp_path):
    case = {"task": "read", "prompt": "读取", "path": "../outside.txt", "text": "青禾"}
    with pytest.raises(ValueError, match="评测文件路径"):
        asyncio.run(evaluate_case(case, None, tmp_path))
