import codecs
import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

import yaml

from ..llm import mask_credentials
from ..storage import atomic_write_text, try_file_lock
from .types import (
    INDEX_BYTES,
    NOTE_BYTES,
    NOTE_NAME,
    Note,
    Operation,
    checked_text,
    clip_index,
)


def _header(stream: BinaryIO) -> dict[str, str]:
    if stream.readline(5).rstrip(b"\r\n") != b"---":
        raise ValueError("缺少笔记头")
    lines = []
    for _ in range(29):
        line = stream.readline(8193)
        if not line or len(line) > 8192:
            break
        if line.rstrip(b"\r\n") == b"---":
            fields = yaml.load(b"".join(lines).decode("utf-8"), Loader=yaml.BaseLoader)
            if not isinstance(fields, dict):
                break
            result = {
                key: checked_text(fields.get(key), limit)
                for key, limit in (
                    ("type", 64),
                    ("title", 512),
                    ("description", 2048),
                    ("created", 64),
                    ("updated", 64),
                )
            }
            for key in ("created", "updated"):
                if datetime.fromisoformat(result[key]).tzinfo is None:
                    raise ValueError("笔记时间缺少时区")
            return result
        lines.append(line)
    raise ValueError("无效的笔记头")


def _encode_note(op: Operation, existing: Note | None) -> str:
    now = datetime.now(UTC)
    if existing:
        now = max(
            now, datetime.fromisoformat(existing.updated) + timedelta(microseconds=1)
        )
    updated = now.isoformat()
    fields = {
        "type": op.kind,
        "title": op.title,
        "description": op.description,
        "created": existing.created if existing else updated,
        "updated": updated,
    }
    header = "\n".join(
        f"{key}: {json.dumps(value, ensure_ascii=False)}"
        for key, value in fields.items()
    )
    content = f"---\n{header}\n---\n\n{op.body}\n"
    data = content.encode("utf-8")
    if len(data) > NOTE_BYTES or _header(BytesIO(data)) != fields:
        raise ValueError("笔记元数据无法完整读回")
    return content


class MemoryStore:
    """One directory of independent Markdown notes with a rebuildable index."""

    def __init__(self, base: Path, scope: str, *, secrets: tuple[str, ...] = ()):
        self.root = base.resolve() / ".zhisway" / "memory"
        self.scope = scope
        self._secrets = secrets

    def _path(self, name: str) -> Path:
        path = self.root / name
        if path.resolve() != path:
            raise ValueError("笔记路径超出管理范围")
        return path

    @contextmanager
    def _locked(self):
        lock_path = self._path(".memory.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock = try_file_lock(self._path(lock_path.name))
        if lock is None:
            raise OSError("笔记目录正在写入")
        try:
            yield
        finally:
            lock.close()

    def _read(self, filename: str, *, version: bool = False, body: bool = False):
        match = NOTE_NAME.fullmatch(filename)
        if not match:
            raise ValueError("无效的笔记文件名")
        path = self._path(filename)
        if not path.is_file():
            raise FileNotFoundError(filename)
        with path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            if stat.st_size > NOTE_BYTES:
                raise ValueError("笔记过大")
            fields = _header(stream)
            if fields["type"] != match[1]:
                raise ValueError("文件类型不符")
            text = stream.read(NOTE_BYTES + 1).decode("utf-8").strip() if body else ""
            file_version = None
            if version:
                stream.seek(0)
                data = stream.read(NOTE_BYTES + 1)
                if len(data) > NOTE_BYTES:
                    raise ValueError("笔记过大")
                file_version = (stat.st_ino, stat.st_mtime_ns, sha256(data).digest())
        return Note(
            self.scope,
            filename,
            fields["type"],
            fields["title"],
            fields["description"],
            fields["created"],
            fields["updated"],
            stat.st_mtime,
            file_version,
        ), text

    def scan(self, *, version: bool = False, limit: int | None = None) -> list[Note]:
        self._path(".")
        files = []
        for path in self.root.glob("*.md"):
            note_id = f"{self.scope}:{path.name}"
            if (
                NOTE_NAME.fullmatch(path.name)
                and mask_credentials(note_id, self._secrets) == note_id
            ):
                try:
                    files.append(
                        (-path.stat(follow_symlinks=False).st_mtime_ns, path.name)
                    )
                except OSError:
                    continue
        notes = []
        for _, name in sorted(files):
            try:
                note, _ = self._read(name, version=version)
            except (OSError, ValueError, RuntimeError, yaml.YAMLError):
                continue
            notes.append(note)
            if limit is not None and len(notes) >= limit:
                break
        return notes

    def body(self, filename: str) -> tuple[Note, str]:
        return self._read(filename, body=True)

    def editable(self, filename: str) -> tuple[Note, str]:
        return self._read(filename, version=True, body=True)

    def _generation(self) -> str:
        try:
            return self._path(".generation").read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return ""

    def capture(self) -> tuple[str, list[Note], str]:
        if not self._path(".").is_dir():
            return "", [], ""
        with self._locked():
            if self._path(".index-dirty").exists():
                self._rebuild()
            return self.index(), self.scan(version=True), self._generation()

    def clear(self) -> int:
        with self._locked():
            notes = self.scan()
            atomic_write_text(self._path(".generation"), uuid4().hex + "\n")
            atomic_write_text(self._path(".index-dirty"), "rebuild\n")
            try:
                for note in notes:
                    self._path(note.filename).unlink(missing_ok=True)
            finally:
                self._rebuild()
            return len(notes)

    def files(self) -> list[str]:
        names = [note.filename for note in self.scan()]
        if self._path("MEMORY.md").is_file():
            names.append("MEMORY.md")
        return sorted(names)

    def _rebuild(self):
        entries = [
            f"- [{n.title}]({n.filename}) — {n.description}" for n in self.scan()
        ]
        index = mask_credentials("\n".join(entries), self._secrets)
        atomic_write_text(self._path("MEMORY.md"), clip_index(index))
        self._path(".index-dirty").unlink(missing_ok=True)

    def index(self) -> str:
        if self._path(".index-dirty").exists():
            with self._locked():
                if self._path(".index-dirty").exists():
                    self._rebuild()
        path = self._path("MEMORY.md")
        if not path.is_file():
            return ""
        with path.open("rb") as stream:
            data = stream.read(INDEX_BYTES + 4)
        # Discard only a partial UTF-8 character at the bounded read edge.
        text = codecs.getincrementaldecoder("utf-8")().decode(
            data, final=len(data) < INDEX_BYTES + 4
        )
        return clip_index(text)

    def apply(
        self,
        operations: list[Operation],
        seen: dict[str, Note],
        *,
        generation: str | None = None,
    ) -> None:
        with self._locked():
            if generation is not None and generation != self._generation():
                return
            if self._path(".index-dirty").exists():
                self._rebuild()
            writes = []
            for op in operations:
                path = self._path(op.filename)
                expected = seen.get(f"{self.scope}:{op.filename}")
                if op.op == "create":
                    if expected or path.exists():
                        raise ValueError("创建的笔记已存在")
                else:
                    current, _ = self._read(op.filename, version=True)
                    if not expected or current.version != expected.version:
                        raise ValueError("笔记版本已变化")
                writes.append(
                    (
                        path.name,
                        None if op.op == "delete" else _encode_note(op, expected),
                    )
                )
            self._path("MEMORY.md")
            atomic_write_text(self._path(".index-dirty"), "rebuild\n")
            for name, content in writes:
                path = self._path(name)
                if content is None:
                    path.unlink()
                else:
                    atomic_write_text(path, content)
            self._rebuild()
