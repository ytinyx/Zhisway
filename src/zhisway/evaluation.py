"""Run and score isolated file and test tasks through the normal Agent."""

import asyncio
import json
import re
from contextlib import aclosing
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from time import perf_counter

from .agent import Agent
from .agent.event import Phase
from .conversation import Conversation
from .llm import Provider, ProviderError
from .permission import Outcome
from .permission.engine import new_engine
from .permission.sandbox import project_target
from .tool import DEFAULT_TIMEOUT, Registry, Result, Tool, parse_arguments
from .tool.bash import BashTool
from .tool.read_file import MAX_LINES, ReadFileTool
from .tool.write_file import WriteFileTool

_TEST_COMMAND = "python -m unittest -q"
_TEST_SUITES = {
    "pass": ("self.assertEqual(2 + 2, 4)",),
    "fail": ("self.assertEqual(2 + 2, 5)",),
    "two_pass": ("self.assertEqual(2 + 2, 4)", "self.assertTrue('ok'.isalpha())"),
}


@dataclass(frozen=True)
class _Task:
    kind: str
    prompt: str
    tool: Tool
    arguments: dict[str, str]
    path: Path | None = None
    text: str = ""
    expected_exit_code: int | None = None
    expected_tests: int | None = None

    @property
    def requires_approval(self) -> bool:
        return self.tool.category != "read"


class _EvaluationRegistry(Registry):
    def __init__(self, task: _Task) -> None:
        super().__init__()
        self.task = task
        self.register(task.tool)
        self.approved = False
        self.dispatched = False
        self.rejected = False

    def matches(self, name: str, raw_arguments: str) -> bool:
        if name != self.task.tool.name():
            return False
        try:
            arguments = parse_arguments(raw_arguments)
        except (TypeError, ValueError):
            return False
        if self.task.kind == "read":
            for key, default in (("offset", 0), ("limit", MAX_LINES)):
                value = arguments.get(key)
                if type(value) is int and value == default:
                    del arguments[key]
        return arguments == self.task.arguments

    async def execute(
        self, name: str, args: str, timeout: float = DEFAULT_TIMEOUT
    ) -> Result:
        if (
            self.dispatched
            or not self.matches(name, args)
            or (self.task.requires_approval and not self.approved)
        ):
            self.rejected = True
            return Result("评测仅允许一次预定工具及其参数", is_error=True)
        self.dispatched = True
        return await super().execute(name, args, timeout)


def _prepare_task(case: dict, root: Path) -> _Task:
    kind = case.get("task")
    prompt = case.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("评测提问为空")
    if kind == "test":
        suite = case.get("suite")
        if not isinstance(suite, str) or suite not in _TEST_SUITES:
            raise ValueError("未知评测测试套件")
        methods = _TEST_SUITES[suite]
        source = "import unittest\n\n\nclass EvaluationTests(unittest.TestCase):\n"
        for index, assertion in enumerate(methods, 1):
            source += f"    def test_case_{index}(self):\n        {assertion}\n\n"
        (root / "test_evaluation_fixture.py").write_text(source, encoding="utf-8")
        return _Task(
            kind,
            prompt,
            BashTool(root),
            {"command": _TEST_COMMAND},
            expected_exit_code=int(suite == "fail"),
            expected_tests=len(methods),
        )
    if kind not in ("read", "write"):
        raise ValueError("未知评测任务")
    path, answer = case.get("path"), case.get("text")
    if not isinstance(answer, str) or not isinstance(path, str):
        raise TypeError("评测文件路径和文本必须是字符串")
    if (
        any(character in path for character in '\\:*?"<>|')
        or any(part in ("", ".", "..") for part in path.split("/"))
        or PureWindowsPath(path).anchor
        or project_target(root, path) != path
    ):
        raise ValueError("评测文件路径必须在临时工作区内")
    target = root / path
    if kind == "read":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(answer.encode("utf-8"))
        return _Task(kind, prompt, ReadFileTool(root), {"path": path}, target, answer)
    return _Task(
        kind,
        prompt,
        WriteFileTool(root),
        {"path": path, "content": answer},
        target,
        answer,
    )


async def evaluate_case(
    case: dict, provider: Provider, work_dir: Path, *, secrets: tuple[str, ...] = ()
) -> dict:
    """Evaluate one case in a caller-owned fresh temporary directory."""
    start = perf_counter()
    root = work_dir.resolve(strict=True)
    task = _prepare_task(case, root)
    registry = _EvaluationRegistry(task)
    agent = Agent(
        provider,
        registry,
        secrets=secrets,
        permission_engine=new_engine(root, user_home=root / ".evaluation-home"),
    )
    conversation = Conversation()
    report = {"task": task.kind, "tool": task.tool.name()}
    failure = ""
    receipt = None
    done = False
    tool_events = 0
    try:
        async with (
            asyncio.timeout(60),
            aclosing(agent.run(conversation, task.prompt)) as events,
        ):
            async for event in events:
                if event.approval is not None:
                    approval = event.approval
                    if (
                        task.requires_approval
                        and not registry.approved
                        and not registry.dispatched
                        and registry.matches(approval.name, approval.details)
                    ):
                        registry.approved = True
                        approval.respond.set_result(Outcome.ALLOW_ONCE)
                    else:
                        approval.respond.set_result(Outcome.DENY_ONCE)
                        failure = "模型请求审批的工具或参数与题设不符"
                elif event.tool is not None and event.tool.phase is Phase.END:
                    tool_events += 1
                    receipt = event.tool.result
                    if (
                        registry.rejected
                        or tool_events != 1
                        or event.tool.name != task.tool.name()
                    ):
                        failure = "模型请求了题设之外的工具或参数，或重复调用"
                    elif not registry.dispatched:
                        failure = "预定工具未执行，请检查模型提交的参数"
                    elif receipt is None or receipt.is_error:
                        failure = "预定工具执行失败"
                elif event.err is not None:
                    failure = (
                        str(event.err)
                        if isinstance(event.err, ProviderError)
                        else "模型请求失败"
                    )
                elif event.notice:
                    failure = "Agent 未完成正常回合"
                done = done or event.done
                if failure:
                    break
    except TimeoutError:
        failure = "等待 Agent 和工具超过 60 秒"

    if not failure:
        if not done or receipt is None:
            failure = "模型未执行预定工具并完成回合"
        else:
            failure = _verify_result(
                task, receipt, conversation.messages()[-1].content, report
            )
    report.update(
        passed=not failure,
        reason=failure or "实际工具结果符合题设",
        duration_ms=int((perf_counter() - start) * 1000),
    )
    return report


def _verify_result(task: _Task, receipt: Result, reply: str, report: dict) -> str:
    if task.kind == "read":
        if receipt.file_content != task.text:
            return "读取回执与预置文件内容不一致"
        return "" if reply == task.text else "最终回复与预置文件内容不一致"
    if task.kind == "write":
        assert task.path is not None
        if not task.path.is_file() or task.path.read_bytes() != task.text.encode(
            "utf-8"
        ):
            return "磁盘文件与题设要求的 UTF-8 字节不一致"
        return ""

    count = re.search(r"^Ran (\d+) tests? in ", receipt.content, re.MULTILINE)
    tests_run = int(count[1]) if count else None
    report.update(exit_code=receipt.exit_code, tests_run=tests_run)
    if receipt.exit_code != task.expected_exit_code or tests_run != task.expected_tests:
        return f"测试退出码或数量不符，预期退出码 {task.expected_exit_code}，共 {task.expected_tests} 项"
    expected_status = "FAILED (failures=1)" if task.expected_exit_code else "OK"
    if expected_status not in receipt.content.splitlines():
        return "测试结果摘要不符合题设"
    try:
        result = json.loads(reply)
    except (ValueError, RecursionError):
        return "模型最终回复不是题设要求的 JSON 对象"
    if (
        not isinstance(result, dict)
        or type(result.get("exit_code")) is not int
        or type(result.get("tests_run")) is not int
        or result
        != {
            "exit_code": receipt.exit_code,
            "tests_run": tests_run,
            "status": "failed" if task.expected_exit_code else "passed",
        }
    ):
        return "模型最终回复的测试退出码、数量或状态与实际回执不符"
    return ""
