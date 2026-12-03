import json
import os
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from hashlib import sha256
from pathlib import Path

from ..llm import mask_credentials
from ..tool.file_history import Change

VERSION_BYTES = 64 * 1024
VERSION_LINES = 4000
PREVIEW_BYTES = 512 * 1024
LINE_BYTES = 1024
CONTEXT_LINES = 2


def _text(data: bytes | None, secrets: tuple[str, ...]) -> str | None:
    if data is None or len(data) > VERSION_BYTES:
        return None
    try:
        text = mask_credentials(data.decode("utf-8"), secrets)
    except UnicodeDecodeError:
        return None
    if (
        len(text.encode("utf-8")) > VERSION_BYTES
        or len(text.splitlines()) > VERSION_LINES
    ):
        return None
    return text


@dataclass(frozen=True)
class ObservedWrite:
    transaction: str
    call_id: str
    checkout: str
    change: Change
    before: str | None
    after: str | None

    @classmethod
    def capture(cls, call_id, checkout, transaction, change, before, after, secrets):
        return cls(
            transaction,
            call_id,
            checkout,
            change,
            _text(before, secrets),
            _text(after, secrets),
        )


@dataclass
class TrackedFile:
    first: ObservedWrite
    last: ObservedWrite
    disconnected: bool = False
    commits: tuple[dict, ...] = ()

    @property
    def unchanged(self) -> bool:
        return (
            not self.disconnected and self.first.change.before == self.last.change.after
        )


def _line(text: str) -> tuple[str, str, bool]:
    if text.endswith("\r\n"):
        body, ending = text[:-2], "crlf"
    elif text.endswith("\n"):
        body, ending = text[:-1], "lf"
    else:
        body, ending = text, ""
    data = body.encode("utf-8")
    return (
        data[:LINE_BYTES].decode("utf-8", errors="ignore"),
        ending,
        len(data) > LINE_BYTES,
    )


def _diff(before: str, after: str) -> tuple[int, int, list[dict], bool]:
    left = before.splitlines(keepends=True)
    right = after.splitlines(keepends=True)
    added = removed = 0
    rows = []
    truncated = False

    def append(
        kind: str, source: str, old_line: int | None, new_line: int | None
    ) -> None:
        nonlocal truncated
        text, ending, clipped = _line(source)
        truncated |= clipped
        rows.append(
            {
                "kind": kind,
                "line": old_line if old_line is not None else new_line,
                "old_line": old_line,
                "new_line": new_line,
                "text": text,
                "ending": ending,
            }
        )

    matcher = SequenceMatcher(None, left, right)
    for group in matcher.get_grouped_opcodes(CONTEXT_LINES):
        for kind, old_start, old_end, new_start, new_end in group:
            if kind == "equal":
                for offset, source in enumerate(left[old_start:old_end], 1):
                    append("context", source, old_start + offset, new_start + offset)
                continue
            for index in range(old_start, old_end):
                append("remove", left[index], index + 1, None)
            for index in range(new_start, new_end):
                append("add", right[index], None, index + 1)
            removed += old_end - old_start
            added += new_end - new_start
    return added, removed, rows, truncated


class RunChanges:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.incomplete = False
        self.transactions: set[str] = set()
        self.files: dict[str, TrackedFile] = {}
        self.rows: dict[str, dict] = {}
        self.version_bytes = 0
        self.preview_bytes = 0

    def mark_incomplete(self) -> bool:
        updated = not self.incomplete
        self.incomplete = True
        return updated

    def record(self, seen: ObservedWrite, secrets: tuple[str, ...]) -> dict | None:
        if seen.transaction in self.transactions:
            return None
        self.transactions.add(seen.transaction)
        path_key = str(Path(seen.change.path))
        if os.name == "nt":
            path_key = path_key.casefold()
        key = sha256(f"{self.run_id}\0{seen.checkout}\0{path_key}".encode()).hexdigest()
        existing = self.files.get(key)
        step = {
            "call_id": mask_credentials(seen.call_id, secrets),
            "before_size": seen.change.before.size
            if seen.change.before is not None
            else None,
            "after_size": seen.change.after.size
            if seen.change.after is not None
            else None,
        }
        tracked = TrackedFile(
            replace(seen, after=None), replace(seen, before=None), commits=(step,)
        )
        if existing is not None:
            tracked = TrackedFile(
                existing.first,
                replace(seen, before=None),
                existing.disconnected
                or existing.last.change.after != seen.change.before,
                (*existing.commits, step),
            )
            self.version_bytes -= self._version_size(existing)
        if self.version_bytes + self._version_size(tracked) > PREVIEW_BYTES:
            tracked.first = replace(tracked.first, before=None)
            tracked.last = replace(tracked.last, after=None)
        self.version_bytes += self._version_size(tracked)
        self.files[key] = tracked
        previous_row = self.rows.get(key)
        if previous_row is not None:
            self.preview_bytes -= self._row_size(previous_row)
        if tracked.unchanged:
            self.rows.pop(key, None)
            return {"key": key, "change": None}

        change = self._row(key, tracked, secrets)
        size = self._row_size(change)
        if self.preview_bytes + size > PREVIEW_BYTES:
            change.update(rows=[], preview="unavailable")
        else:
            self.preview_bytes += size
        self.rows[key] = change
        return {"key": key, "change": change}

    @staticmethod
    def _version_size(file: TrackedFile) -> int:
        return sum(
            len((text or "").encode("utf8"))
            for text in (file.first.before, file.last.after)
        )

    @staticmethod
    def _row_size(change: dict) -> int:
        rows = change["rows"]
        return len(json.dumps(rows, ensure_ascii=False).encode("utf8")) if rows else 0

    def _row(self, key: str, file: TrackedFile, secrets: tuple[str, ...]) -> dict:
        row = {
            "key": key,
            "path": mask_credentials(file.last.change.path, secrets),
            "call_id": mask_credentials(file.last.call_id, secrets),
            "kind": "added" if file.first.change.before is None else "modified",
            "steps": len(file.commits),
            "added": None,
            "removed": None,
            "rows": [],
            "preview": "unavailable",
            "truncated": False,
        }
        before, after = file.first.before, file.last.after
        if file.disconnected:
            row.update(kind="modified", preview="discontinuous", commits=file.commits)
        elif before is not None and after is not None:
            if before == after and file.first.change.before is not None:
                row["preview"] = "redacted"
            else:
                added, removed, rows, truncated = _diff(before, after)
                row.update(
                    added=added,
                    removed=removed,
                    rows=rows,
                    preview="ready",
                    truncated=truncated,
                )
        return row
