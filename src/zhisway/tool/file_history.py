"""Journal workspace changes made by built-in file tools."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from ..compact.state import SessionContext, session_path
from ..session.load import load_session
from ..session.writer import session_lock, workspace_lock_path, workspace_pending_owner
from ..storage import try_file_lock

MAX_VERSION_BYTES = 16 * 1024**2
MAX_SESSION_BYTES = 256 * 1024**2
_ID = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
ACTIVE_HISTORY: ContextVar[FileHistory | None] = ContextVar(
    "file_history", default=None
)


class HistoryError(OSError):
    """A safe summary for a failed checkpoint operation."""


@dataclass(frozen=True, slots=True)
class Image:
    digest: str
    size: int
    mode: int

    @classmethod
    def parse(cls, raw: dict | None) -> Image | None:
        if raw is None:
            return None
        image = cls(**raw)
        if (
            not _DIGEST.fullmatch(image.digest)
            or type(image.size) is not int
            or image.size < 0
            or type(image.mode) is not int
            or not 0 <= image.mode <= 0o7777
        ):
            raise HistoryError("回退文件版本记录损坏。")
        return image


@dataclass(frozen=True, slots=True)
class Change:
    path: str
    before: Image | None
    after: Image | None

    @classmethod
    def parse(cls, raw: dict) -> Change:
        return cls(raw["path"], Image.parse(raw["before"]), Image.parse(raw["after"]))


@dataclass(frozen=True, slots=True)
class FilePlan:
    start: str
    target: str
    changes: tuple[Change, ...]


def _replace(path: Path, data: bytes, mode: int | None = None) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(
            dir=path.parent, prefix=".zhisway-", delete=False
        ) as file:
            temporary = Path(file.name)
            file.write(data)
            if mode is not None and os.name != "nt":
                os.chmod(temporary, mode)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _json(path: Path, value: object) -> None:
    _replace(path, json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _image(path: Path) -> Image | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.is_symlink():
        raise HistoryError("回退目标需要是独立的普通文件。")
    with path.open("rb") as stream:
        original = os.fstat(stream.fileno())
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        current = path.lstat()
    if (original.st_ino, original.st_mtime_ns, original.st_size, original.st_mode) != (
        current.st_ino,
        current.st_mtime_ns,
        current.st_size,
        current.st_mode,
    ) or info.st_ino != original.st_ino:
        raise HistoryError(f"文件在读取期间发生外部修改：{path.name}")
    return Image(
        digest, current.st_size, stat.S_IMODE(current.st_mode) if os.name != "nt" else 0
    )


class FileHistory:
    def __init__(
        self,
        session: SessionContext,
        *,
        tracked: bool = True,
        writer_owned: bool = True,
        observe_write: Callable[[str, Change, bytes | None, bytes], None] | None = None,
        note_untracked: Callable[[], None] | None = None,
    ) -> None:
        self.session = session
        self.root = session.operation_root
        self._parts = (
            (session.session_id, "worktree-checkpoints", session.checkout_id)
            if session.checkout_id
            else (session.session_id, "checkpoints")
        )
        self.directory = session_path(session.work_dir, *self._parts)
        self.pending = self.directory / "pending.json"
        self.pointer = workspace_lock_path(
            session.work_dir, session.checkout_id, "workspace.pending"
        )
        self.coverage_gap = False
        self.tracked = tracked
        self.writer_owned = writer_owned
        self.observe_write = observe_write
        self.note_untracked = note_untracked

    def _local(self, name: str) -> Path:
        return session_path(self.session.work_dir, *self._parts, name)

    def _target(self, relative: str) -> Path:
        path = Path(relative)
        if (
            path.is_absolute()
            or not path.parts
            or path.drive
            or ".." in path.parts
            or any(part.casefold() in (".git", ".zhisway") for part in path.parts)
        ):
            raise HistoryError("回退文件路径超出受管范围。")
        target = self.root / path
        if target.resolve() != target:
            raise HistoryError(f"文件路径发生重定向：{relative}")
        return target

    def _entries(self) -> list[dict]:
        try:
            raw = json.loads(self._local("files.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        if not isinstance(raw, list) or any(
            not isinstance(item, dict) or not _ID.fullmatch(item.get("id", ""))
            for item in raw
        ):
            raise HistoryError("文件变更链记录损坏。")
        return raw

    def head(self) -> str:
        entries = self._entries()
        return entries[-1]["id"] if entries else ""

    def _backup(self, target: Path, image: Image | None) -> None:
        if image is None:
            return
        if image.size > MAX_VERSION_BYTES:
            raise HistoryError("文件版本超过备份容量。")
        name = "image-" + image.digest
        file = self._local(name)
        if file.is_file():
            self._data(image)
            return
        total = sum(p.stat().st_size for p in self.directory.glob("image-*"))
        if total + image.size > MAX_SESSION_BYTES:
            raise HistoryError("会话文件备份容量不足。")
        with target.open("rb") as stream:
            data = stream.read(MAX_VERSION_BYTES + 1)
        if len(data) != image.size or hashlib.sha256(data).hexdigest() != image.digest:
            raise HistoryError(f"文件在备份期间发生外部修改：{target.name}")
        _replace(file, data, 0o600)

    def _data(self, image: Image) -> bytes:
        if image.size > MAX_VERSION_BYTES:
            raise HistoryError("备份版本超过容量上限。")
        path = self._local("image-" + image.digest)
        if not path.is_file() or path.stat().st_nlink != 1:
            raise HistoryError(f"备份缺失：{path.name}")
        with path.open("rb") as stream:
            data = stream.read(MAX_VERSION_BYTES + 1)
        if len(data) != image.size or hashlib.sha256(data).hexdigest() != image.digest:
            raise HistoryError(f"备份损坏：{path.name}")
        return data

    @contextmanager
    def _locked(self) -> Iterator[None]:
        path = workspace_lock_path(
            self.session.work_dir, self.session.checkout_id, "workspace.lock"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = try_file_lock(path)
        if lock is None:
            raise HistoryError("当前工作区正在写入，请稍后重试。")
        try:
            yield
        finally:
            lock.close()

    def _begin(self, record: dict) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        _replace(self.pointer, self.session.session_id.encode("ascii"), 0o600)
        _json(self._local("pending.json"), record)

    def _finish(self) -> None:
        self._local("pending.json").unlink(missing_ok=True)
        self.pointer.unlink(missing_ok=True)

    def _prune_unused_images(self) -> None:
        referenced = {
            "image-" + item["before"]["digest"]
            for item in self._entries()
            if item.get("before") is not None and not item.get("gap")
        }
        for path in self.directory.glob("image-*"):
            if path.name not in referenced:
                try:
                    self._local(path.name).unlink(missing_ok=True)
                except (OSError, RuntimeError):
                    continue

    def _apply(self, change: Change) -> None:
        target = self._target(change.path)
        actual = _image(target)
        if actual == change.after:
            return
        if actual != change.before:
            raise self._conflict(change)
        if change.after is None:
            target.unlink()
        else:
            data = self._data(change.after)
            target.parent.mkdir(parents=True, exist_ok=True)
            if _image(self._target(change.path)) != change.before:
                raise self._conflict(change)
            _replace(target, data, change.after.mode)

    def _conflict(self, change: Change) -> HistoryError:
        def describe(image: Image | None) -> str:
            if image is None:
                return "文件不存在"
            backup = self._local("image-" + image.digest)
            saved = f" · 备份 {backup}" if backup.is_file() else ""
            return image.digest + saved

        return HistoryError(
            f"会话 {self.session.session_id} 的文件存在外部版本冲突：{change.path}\n"
            f"可辨认版本 {describe(change.before)}\n"
            f"结算目标 {describe(change.after)}\n"
            "留存外部编辑后恢复上述任一版本，再输入 /rewind retry。"
        )

    def _settle_local(
        self, on_commit: Callable[[dict, Change], None] | None = None
    ) -> None:
        try:
            record = json.loads(self._local("pending.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._finish()
            return
        if record["kind"] == "write":
            entry = record["entry"]
            change = Change.parse(entry)
            current = _image(self._target(change.path))
            if current == change.after and change.after != change.before:
                entries = self._entries()
                if not entries or entries[-1]["id"] != entry["id"]:
                    _json(self._local("files.json"), [*entries, entry])
                    if on_commit is not None:
                        on_commit(entry, change)
            elif current != change.before:
                raise self._conflict(change)
        elif record["kind"] == "rewind":
            committed = record["id"] in load_session(self.session).committed_rewinds
            changes = tuple(Change.parse(item) for item in record["changes"])
            if committed:
                for change in changes:
                    self._apply(change)
                _json(self._local("files.json"), record["entries"])
            else:
                for change in reversed(changes):
                    self._apply(Change(change.path, change.after, change.before))
        else:
            raise HistoryError("未结算的文件事务记录无效。")
        self._finish()
        self._prune_unused_images()

    def _settle_workspace(self) -> None:
        owner = workspace_pending_owner(self.session.work_dir, self.session.checkout_id)
        if owner is None:
            if self._local("pending.json").exists():
                if self.writer_owned:
                    self._settle_local()
                else:
                    raise HistoryError("有待处理的回退事务，使用 /rewind retry。")
            return
        if owner == self.session.session_id and self.writer_owned:
            self._settle_local()
            return
        try:
            other = SessionContext.open(self.session.work_dir, owner)
            if self.session.checkout_id:
                other = other.in_checkout(self.root, self.session.checkout_id)
        except FileNotFoundError:
            self.pointer.unlink(missing_ok=True)
            return
        lock = session_lock(other)
        if lock is None:
            raise HistoryError(f"会话 {owner} 正在处理文件事务，请稍后重试。")
        try:
            FileHistory(other)._settle_local()
        finally:
            lock.close()

    def settle(self) -> None:
        with self._locked():
            self._settle_workspace()

    def track_write[T](self, target: Path, data: bytes, write: Callable[[], T]) -> T:
        with self._locked():
            self._settle_workspace()
            if not self.tracked or not target.is_relative_to(self.root):
                return self._untracked(write)
            relative = target.relative_to(self.root).as_posix()
            if any(
                part.casefold() in (".git", ".zhisway") for part in Path(relative).parts
            ):
                return self._untracked(write)
            target = self._target(relative)
            before = _image(target)
            mode = before.mode if before else (0 if os.name == "nt" else 0o600)
            after = Image(hashlib.sha256(data).hexdigest(), len(data), mode)
            if before == after:
                return write()
            self.directory.mkdir(parents=True, exist_ok=True)
            gap = len(data) > MAX_VERSION_BYTES
            if not gap:
                try:
                    self._backup(target, before)
                except HistoryError as error:
                    if "容量" not in str(error):
                        raise
                    gap = True
            entry = dict(
                asdict(Change(relative, before, after)), id=uuid4().hex, gap=gap
            )
            self._begin({"kind": "write", "entry": entry})

            def observe(committed: dict, change: Change) -> None:
                if self.observe_write is None or committed["id"] != entry["id"]:
                    return
                before_data = None
                if change.before is None:
                    before_data = b""
                elif not committed["gap"] and change.before.size <= 64 * 1024:
                    try:
                        before_data = self._data(change.before)
                    except (OSError, RuntimeError):
                        pass
                self.observe_write(committed["id"], change, before_data, data)

            try:
                result = write()
                self.coverage_gap = gap
                return result
            finally:
                try:
                    self._settle_local(observe if self.observe_write else None)
                except (OSError, RuntimeError):
                    if self.note_untracked:
                        self.note_untracked()
                    raise

    def _untracked[T](self, write: Callable[[], T]) -> T:
        outcome = write()
        if outcome is not None and self.note_untracked is not None:
            self.note_untracked()
        return outcome

    def _prefix(self, entries: list[dict], target: str) -> int:
        if not target:
            return 0
        for index, entry in enumerate(entries, start=1):
            if entry["id"] == target:
                return index
        raise HistoryError("该检查点已不在有效文件变更链上。")

    def checkpoint_head(self) -> str:
        return (
            f"{self.session.checkout_id}:{self.head()}"
            if self.session.checkout_id
            else self.head()
        )

    def preview_checkpoint(self, head: str, namespace: str | None = None) -> FilePlan:
        if namespace is None:
            namespace, separator, token = head.partition(":")
            if separator:
                head = token
            else:
                namespace = ""
        if namespace != self.session.checkout_id:
            raise HistoryError("该检查点属于另一个工作树，无法回退文件。")
        return self.preview(head)

    def preview(self, target: str) -> FilePlan:
        entries = self._entries()
        start = entries[-1]["id"] if entries else ""
        prefix = self._prefix(entries, target)
        changes: dict[str, Change] = {}
        for item in reversed(entries[prefix:]):
            if item.get("gap"):
                raise HistoryError("文件变更链存在备份覆盖缺口。")
            change = Change.parse(item)
            previous = changes.get(change.path)
            actual = previous.after if previous else _image(self._target(change.path))
            if actual != change.after:
                raise HistoryError(f"存在外部修改或版本缺口：{change.path}")
            if change.before is not None:
                self._data(change.before)
            changes[change.path] = Change(
                change.path,
                previous.before if previous else actual,
                change.before,
            )
        return FilePlan(
            start,
            target,
            tuple(
                change for change in changes.values() if change.before != change.after
            ),
        )

    def rewind(
        self,
        plan: FilePlan,
        transaction: str,
        commit: Callable[[], None],
    ) -> tuple[Path, ...]:
        with self._locked():
            self._settle_workspace()
            if self.preview(plan.target) != plan:
                raise HistoryError("文件计划已变化，请重新预览和确认。")
            self.directory.mkdir(parents=True, exist_ok=True)
            entries = self._entries()[: self._prefix(self._entries(), plan.target)]
            for change in plan.changes:
                self._backup(self._target(change.path), change.before)
            self._begin(
                {
                    "kind": "rewind",
                    "id": transaction,
                    "entries": entries,
                    "changes": [asdict(change) for change in plan.changes],
                }
            )
            try:
                for change in plan.changes:
                    self._apply(change)
                commit()
            except Exception:
                self._settle_local()
                raise
            self._settle_local()
            return tuple(self._target(change.path) for change in plan.changes)
