"""Run a first-party answer adapter against a local JSONL evalset."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import json
import os
import sys
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any


class InvocationError(Exception):
    """Report an invocation problem without revealing input or adapter details."""


def _reject_non_json_constant(_value: str) -> None:
    raise ValueError("Non-JSON numeric constant")


def _load_cases(path: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    ids: set[str] = set()
    try:
        with path.open(encoding="utf-8") as file:
            for line_number, line in enumerate(file, start=1):
                if not line.strip():
                    continue
                try:
                    case = json.loads(line, parse_constant=_reject_non_json_constant)
                except (ValueError, RecursionError):
                    raise InvocationError(
                        f"evalset line {line_number} is not valid JSON"
                    ) from None
                if not isinstance(case, dict):
                    raise InvocationError(
                        f"evalset line {line_number} must be an object"
                    )
                case_id = case.get("id")
                if not isinstance(case_id, str) or not case_id.strip():
                    raise InvocationError(
                        f"evalset line {line_number} must have a nonempty string id"
                    )
                if case_id in ids:
                    raise InvocationError(
                        f"evalset line {line_number} has a duplicate id"
                    )
                ids.add(case_id)
                cases.append(case)
    except UnicodeDecodeError:
        raise InvocationError("evalset must be UTF-8") from None
    except OSError:
        raise InvocationError("could not read the evalset file") from None
    if not cases:
        raise InvocationError("evalset contains no cases")
    return cases


def _load_answer(module_name: str, function_name: str) -> Callable[..., Any]:
    try:
        module = importlib.import_module(module_name)
    except (Exception, SystemExit):  # noqa: BLE001
        raise InvocationError("could not import the adapter module") from None
    try:
        answer = getattr(module, function_name)
    except (Exception, SystemExit):  # noqa: BLE001
        raise InvocationError("could not find the adapter function") from None
    if not callable(answer):
        raise InvocationError("adapter function must be callable")
    return answer


async def _evaluate(
    cases: list[dict[str, Any]], answer: Callable[..., Any]
) -> list[dict[str, Any]]:
    results = []
    task = asyncio.current_task()
    for case in cases:
        case_id = case["id"]
        try:
            result = answer(case)
            if inspect.isawaitable(result):
                result = await result
        except (Exception, SystemExit, asyncio.CancelledError) as error:
            if isinstance(error, asyncio.CancelledError) and task and task.cancelling():
                raise
            results.append({"id": case_id, "passed": False, "reason": "answer failed"})
            continue

        try:
            if (
                not isinstance(result, dict)
                or not isinstance(result.get("passed"), bool)
                or not isinstance(result.get("reason"), str)
            ):
                raise TypeError("Invalid answer result")
            snapshot = json.loads(
                json.dumps({**result, "id": case_id}, allow_nan=False)
            )
        except (TypeError, ValueError, RecursionError):
            snapshot = {
                "id": case_id,
                "passed": False,
                "reason": "answer returned an invalid result",
            }
        results.append(snapshot)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evalset", required=True, type=Path)
    parser.add_argument("--module", required=True)
    parser.add_argument("--func", required=True)
    args = parser.parse_args(argv)

    try:
        cases = _load_cases(args.evalset)
        with (
            open(os.devnull, "w", encoding="utf-8") as adapter_output,
            redirect_stdout(adapter_output),
            redirect_stderr(adapter_output),
        ):
            answer = _load_answer(args.module, args.func)
            results = asyncio.run(_evaluate(cases, answer))
    except InvocationError as error:
        print(f"eval_harness: {error}", file=sys.stderr)
        return 2

    failures = [result for result in results if not result["passed"]]
    report = {
        "passed": len(results) - len(failures),
        "total": len(results),
        "failures": failures,
        "cases": results,
    }
    print(json.dumps(report, allow_nan=False))
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
