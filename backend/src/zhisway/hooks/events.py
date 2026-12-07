import re
from enum import StrEnum
from pathlib import Path
from typing import Any

from ..llm import mask_credentials


class Event(StrEnum):
    SESSION_START = "SessionStart"
    SESSION_END = "SessionEnd"
    SESSION_RESUME = "SessionResume"
    USER_PROMPT_SUBMIT = "UserPromptSubmit"
    PRE_USER_MESSAGE = "PreUserMessage"
    PRE_TOOL_USE = "PreToolUse"
    POST_TOOL_USE = "PostToolUse"
    PRE_COMPACT = "PreCompact"
    POST_COMPACT = "PostCompact"
    STOP = "Stop"
    NOTIFICATION = "Notification"

    @property
    def blocking(self) -> bool:
        return self in (Event.USER_PROMPT_SUBMIT, Event.PRE_TOOL_USE)


HTTP_LIMIT = 64 * 1024
_HTTP_METADATA = frozenset(
    {
        "event",
        "session_id",
        "mode",
        "tool_name",
        "tool_call_id",
        "is_error",
        "trigger",
        "before_tokens",
        "after_tokens",
        "outcome",
        "iteration",
        "attempt",
        "kind",
    }
)
_FIELDS = _HTTP_METADATA | {"cwd", "tool_input", "tool_result", "prompt", "detail"}
FIELD = re.compile(r"[a-zA-Z_][a-zA-Z_0-9-]*(?:\.[a-zA-Z_][a-zA-Z_0-9-]*)*")
_SECRET_KEYS = {
    "apikey",
    "auth",
    "authorization",
    "cookie",
    "password",
    "passwd",
    "secret",
    "token",
    "accesskey",
    "clientsecret",
    "setcookie",
}


def get_field(payload: dict, key: str, default: Any = "") -> Any:
    value: Any = payload
    for part in key.split("."):
        if not isinstance(value, dict) or part not in value:
            return default
        value = value[part]
    return value


def redact(value: Any, secrets: tuple[str, ...], depth: int = 0) -> Any:
    if depth >= 24:
        return "[redacted]"
    if isinstance(value, dict):
        return {
            mask_credentials(key, secrets): (
                "[redacted]"
                if re.sub(r"[^a-z0-9]", "", key.casefold()) in _SECRET_KEYS
                else redact(item, secrets, depth + 1)
            )
            for key, item in value.items()
            if isinstance(key, str)
        }
    if isinstance(value, list):
        return [redact(item, secrets, depth + 1) for item in value]
    if isinstance(value, str):
        return mask_credentials(value, secrets)
    return value


def make_payload(
    event: Event,
    session_id: str,
    cwd: Path,
    mode: str,
    secrets: tuple[str, ...] = (),
    **fields: Any,
) -> dict:
    data = redact(
        {"event": str(event), "session_id": session_id, "cwd": str(cwd), "mode": mode}
        | {key: value for key, value in fields.items() if key in _FIELDS},
        secrets,
    )
    for key in ("tool_result", "detail"):
        if isinstance(data.get(key), str):
            data[key] = (
                data[key]
                .encode("utf-8", errors="replace")[:2048]
                .decode("utf-8", errors="ignore")
            )
    return data


def selectable(field: str) -> bool:
    return (
        len(field) <= 120
        and FIELD.fullmatch(field) is not None
        and field.split(".")[0] in _FIELDS
    )


def http_payload(payload: dict, extras: tuple[str, ...] = ()) -> dict:
    result = {key: value for key, value in payload.items() if key in _HTTP_METADATA}
    missing = object()
    for field in sorted(extras, key=lambda item: (item.count("."), item)):
        value = get_field(payload, field, missing)
        if value is missing:
            continue
        container = result
        *parents, key = field.split(".")
        for handle in parents:
            container = container.setdefault(handle, {})
        container[key] = value
    return result
