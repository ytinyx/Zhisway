import re
from dataclasses import dataclass

from ..llm import mask_credentials

TYPE_SCOPE = {
    "user_preference": "user",
    "correction_feedback": "user",
    "project_knowledge": "project",
    "reference_material": "project",
}
SLUG = re.compile(r"[a-z0-9_]{1,64}")
NOTE_NAME = re.compile(r"(" + "|".join(TYPE_SCOPE) + r")_([a-z0-9_]{1,64})\.md")
# Plain single-line metadata must survive both JSON quoting and YAML loading.
INVALID_METADATA = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ufffe\uffff]")
INDEX_BYTES = 25_000
INDEX_LINES = 200
NOTE_BYTES = 65_536


@dataclass(frozen=True)
class TurnSnapshot:
    turn_id: str
    user: str
    assistant: str


@dataclass(frozen=True)
class Note:
    scope: str
    filename: str
    kind: str
    title: str
    description: str
    created: str
    updated: str
    mtime: float
    version: tuple[int, int, bytes] | None

    @property
    def id(self) -> str:
        return f"{self.scope}:{self.filename}"

    def summary(self) -> dict[str, str]:
        return {
            "id": self.id,
            "type": self.kind,
            "title": self.title,
            "description": self.description,
        }


def checked_text(value: object, limit: int, *, multiline: bool = False) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or "\x00" in value
        or len(value.encode("utf-8")) > limit
        or (not multiline and INVALID_METADATA.search(value))
    ):
        raise ValueError("无效的笔记字段")
    return value.strip() if multiline else value


@dataclass(frozen=True)
class Operation:
    op: str
    scope: str
    kind: str
    filename: str
    title: str = ""
    description: str = ""
    body: str = ""

    @classmethod
    def parse(cls, raw: object, secrets: tuple[str, ...]) -> "Operation":
        if not isinstance(raw, dict):
            raise TypeError("无效的笔记操作")
        base = {"op", "scope", "type", "slug"}
        fields = (
            base
            if raw.get("op") == "delete"
            else base | {"title", "description", "body"}
        )
        if set(raw) != fields or not all(isinstance(v, str) for v in raw.values()):
            raise ValueError("无效的笔记字段")
        op, scope, kind, slug = (raw[key] for key in ("op", "scope", "type", "slug"))
        filename = f"{kind}_{slug}.md"
        note_id = f"{scope}:{filename}"
        if (
            op not in ("create", "update", "delete")
            or TYPE_SCOPE.get(kind) != scope
            or not SLUG.fullmatch(slug)
            or mask_credentials(note_id, secrets) != note_id
        ):
            raise ValueError("无效的笔记操作或目标")
        if op == "delete":
            return cls(op, scope, kind, filename)
        return cls(
            op,
            scope,
            kind,
            filename,
            checked_text(mask_credentials(raw["title"], secrets), 512),
            checked_text(mask_credentials(raw["description"], secrets), 2048),
            checked_text(
                mask_credentials(raw["body"], secrets), 50_000, multiline=True
            ),
        )


def clip_index(text: str) -> str:
    lines = text.splitlines()
    if len(lines) <= INDEX_LINES and len(text.encode("utf-8")) <= INDEX_BYTES:
        return text
    marker = "(index truncated)"
    prefix = "\n".join(lines[: INDEX_LINES - 1]).encode("utf-8")
    prefix = prefix[: INDEX_BYTES - len(marker) - 1]
    return prefix.decode("utf-8", errors="ignore").rstrip() + "\n" + marker
