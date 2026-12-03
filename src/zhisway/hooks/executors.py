import json
from dataclasses import dataclass
from pathlib import Path
from string import Formatter

import httpx

from ..tool.process import run_shell
from .events import HTTP_LIMIT, Event, get_field, http_payload
from .models import Action


@dataclass(frozen=True)
class ActionResult:
    reason: str = ""
    prompt: str = ""
    notice: str = ""


def _serialize(value: object) -> bytes:
    data = json.dumps(
        value, sort_keys=True, ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    if len(data) > HTTP_LIMIT:
        raise ValueError("钩子输入超过大小上限")
    return data


def _render(template: str, values: dict) -> bytes:
    parts = []
    missing = object()
    for literal, field, fmt, conversion in Formatter().parse(template):
        parts.append(literal)
        if field is None:
            continue
        value = get_field(values, field, missing)
        if fmt or conversion or value is missing or isinstance(value, (dict, list)):
            raise ValueError("钩子正文模板字段无效")
        parts.append(str(value))
    data = "".join(parts).encode("utf-8")
    if len(data) > HTTP_LIMIT:
        raise ValueError("钩子 HTTP 正文超过大小上限")
    return data


async def run_action(
    action: Action, event: Event, data: dict, root: Path
) -> ActionResult:
    if action.kind == "prompt":
        return ActionResult(prompt=action.text)
    if action.kind == "subagent":
        return ActionResult(notice="[hook subagent] not yet implemented, skipped")
    if action.kind == "shell":
        code, out, err = await run_shell(action.command, _serialize(data) + b"\n", root)
        if code == 2 and event.blocking:
            return ActionResult(reason=err.strip() or out.strip() or "规则拒绝了请求")
        if code:
            return ActionResult(notice=f"退出码 {code} · {err.strip() or out.strip()}")
        return ActionResult(notice=err.strip())
    return await _http(action, event, data)


async def _http(action: Action, event: Event, data: dict) -> ActionResult:
    values = http_payload(data, action.include_fields)
    content = (
        _serialize(values) if action.body is None else _render(action.body, values)
    )
    headers = dict(action.headers)
    if not any(key.casefold() == "content-type" for key in headers):
        headers["Content-Type"] = "application/json"
    headers["Accept-Encoding"] = "identity"
    async with (
        httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=None
        ) as client,
        client.stream(
            action.method, action.url, content=content, headers=headers
        ) as response,
    ):
        if not response.is_success:
            return ActionResult(notice=f"HTTP {response.status_code}")
        if (
            response.headers.get("Content-Encoding", "identity").casefold()
            != "identity"
        ):
            return ActionResult(notice="HTTP 响应使用了额外的编码")
        body = bytearray()
        async for chunk in response.aiter_bytes(8192):
            body += chunk
            if len(body) > HTTP_LIMIT:
                return ActionResult(notice="HTTP 响应超过大小上限")
    if event.blocking and body.strip():
        value = json.loads(body)
        if not isinstance(value, dict):
            return ActionResult(notice="HTTP 决策需要 JSON 对象")
        if value.get("decision") == "block":
            reason = value.get("reason")
            return ActionResult(
                reason=reason.strip()
                if isinstance(reason, str) and reason.strip()
                else "规则拒绝了请求"
            )
    return ActionResult()
