import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_CASES = [
    {"id": "first", "question": "青禾", "expected": {"label": "green"}},
    {"id": "second", "question": "稻田", "expected": {"label": "green"}},
]


def _run(tmp_path, *, contents, adapter, function="answer", module="fixture_answers"):
    evalset = tmp_path / "evalset.jsonl"
    if contents is not None:
        evalset.write_bytes(contents)
    if adapter is not None:
        (tmp_path / "fixture_answers.py").write_text(adapter, encoding="utf-8")

    return subprocess.run(
        [
            sys.executable,
            "-m",
            "common.eval_harness",
            "--evalset",
            str(evalset),
            "--module",
            module,
            "--func",
            function,
        ],
        cwd=_ROOT,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )


def _jsonl(cases):
    return ("\n\n".join(json.dumps(case, ensure_ascii=False) for case in cases)).encode(
        "utf-8"
    )


@pytest.mark.parametrize("asynchronous", [False, True])
def test_eval_runs_full_cases_in_order_and_emits_one_json(asynchronous, tmp_path):
    function = "fixture_answer" if asynchronous else "answer"
    prefix = "async " if asynchronous else ""
    pause = "await asyncio.sleep(0)" if asynchronous else "pass"
    adapter = f"""
import asyncio
import sys
print("adapter import")
seen = []
{prefix}def {function}(case):
    print("adapter output", file=sys.stderr)
    before = list(seen)
    {pause}
    seen.append(case["id"])
    return {{"passed": True, "reason": "correct", "id": "ignored",
            "evidence": {{"case": case, "prior": before}}}}
"""
    result = _run(tmp_path, contents=_jsonl(_CASES), adapter=adapter, function=function)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert len(result.stdout.splitlines()) == 1
    assert json.loads(result.stdout) == {
        "passed": 2,
        "total": 2,
        "failures": [],
        "cases": [
            {
                "id": case["id"],
                "passed": True,
                "reason": "correct",
                "evidence": {"case": case, "prior": [x["id"] for x in _CASES[:index]]},
            }
            for index, case in enumerate(_CASES)
        ],
    }


def test_eval_continues_after_answer_errors_and_invalid_evidence(tmp_path):
    ids = ("exception", "cancelled", "invalid", "unserializable", "mismatch", "last")
    result = _run(
        tmp_path,
        contents=_jsonl({"id": item} for item in ids),
        adapter="""
import asyncio

async def answer(case):
    choice = case["id"]
    if choice == "exception":
        print("private adapter output")
        raise ValueError("private exception detail")
    if choice == "cancelled":
        raise asyncio.CancelledError("private cancellation detail")
    if choice == "invalid":
        return {"passed": 1, "reason": "private invalid result"}
    if choice == "unserializable":
        return {"passed": True, "reason": "ignored", "evidence": object()}
    if choice == "mismatch":
        return {"passed": False, "reason": "unexpected evidence", "observed": "green"}
    return {"passed": True, "reason": "correct"}
""",
    )

    assert result.returncode == 1
    assert result.stderr == ""
    assert "private" not in result.stdout
    report = json.loads(result.stdout)
    assert report["passed"] == 1 and report["total"] == len(ids)
    assert [case["id"] for case in report["cases"]] == list(ids)
    assert report["failures"] == report["cases"][:-1]
    assert all(not case["passed"] and case["reason"] for case in report["failures"])
    assert report["cases"][-2]["observed"] == "green"


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        (None, "read"),
        (b" \n\n", "no cases"),
        (b"\xff", "UTF-8"),
        (b'{"id":"ok"}\ninvalid sensitive input', "line 2"),
        (b"[]\n", "object"),
        (b'{"id":"ok","value":NaN}', "JSON"),
        (b'{"id":" "}', "id"),
        (b'{"question":"empty"}', "id"),
        (b'{"id":3}', "id"),
        (b'{"id":"ok"}\n\n{"id":"ok"}', "duplicate"),
    ],
)
def test_eval_rejects_invalid_jsonl_before_import(tmp_path, contents, message):
    result = _run(
        tmp_path,
        contents=contents,
        adapter='raise RuntimeError("private import detail")',
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert message in result.stderr
    assert "private" not in result.stderr and "sensitive" not in result.stderr


@pytest.mark.parametrize(
    ("module", "adapter", "message"),
    [
        ("missing_fixture_answers", None, "module"),
        ("fixture_answers", 'raise RuntimeError("private import detail")', "module"),
        ("fixture_answers", "other = 1", "function"),
        ("fixture_answers", "answer = 1", "function"),
    ],
)
def test_eval_rejects_missing_or_broken_adapter(tmp_path, module, adapter, message):
    result = _run(tmp_path, contents=_jsonl(_CASES), adapter=adapter, module=module)

    assert result.returncode == 2
    assert result.stdout == ""
    assert message in result.stderr
    assert "private" not in result.stderr and "Traceback" not in result.stderr
