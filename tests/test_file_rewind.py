import asyncio
import subprocess
import sys

import pytest

from zhisway.compact.state import SessionContext
from zhisway.session import SessionWriter
from zhisway.session.rewind import checkpoint_record, rewind_record


def test_file_rewind_restores_bytes_and_removes_created_file(tmp_path):
    from zhisway.tool.file_history import FileHistory

    session = SessionContext.create(tmp_path)
    writer = SessionWriter.open(session)
    history = FileHistory(session)
    base = checkpoint_record("before", history.head())
    writer.append(base)
    original = tmp_path / "original.txt"
    created = tmp_path / "created.txt"
    original.write_bytes(b"old\r\n")
    history.track_write(original, b"updated", lambda: original.write_bytes(b"updated"))
    history.track_write(created, b"new", lambda: created.write_bytes(b"new"))
    after = FileHistory(session)
    plan = after.preview(base.file_head)
    after.rewind(
        plan,
        "a" * 32,
        lambda: writer.append(rewind_record(base.checkpoint_id, "files", "a" * 32)),
    )
    assert original.read_bytes() == b"old\r\n"
    assert not created.exists()
    assert FileHistory(session).head() == ""
    asyncio.run(writer.aclose())


def test_coverage_gap_and_external_version_block_file_restore(tmp_path, monkeypatch):
    from zhisway.tool import file_history

    history = file_history.FileHistory(SessionContext.create(tmp_path))
    target = tmp_path / "test.txt"
    monkeypatch.setattr(file_history, "MAX_VERSION_BYTES", 3)
    target.write_bytes(b"long old")
    history.track_write(target, b"now", lambda: target.write_bytes(b"now"))
    with pytest.raises(file_history.HistoryError, match="覆盖"):
        history.preview("")
    safe_head = history.head()
    history.track_write(target, b"new", lambda: target.write_bytes(b"new"))
    target.write_bytes(b"external")
    with pytest.raises(file_history.HistoryError, match="外部"):
        history.preview(safe_head)
    assert target.read_bytes() == b"external"


def test_interrupted_transaction_compensates_or_keeps_conflict_images(tmp_path):
    from zhisway.tool.file_history import FileHistory, HistoryError

    class Interrupt(BaseException):
        pass

    session = SessionContext.create(tmp_path)
    writer = SessionWriter.open(session)
    history = FileHistory(session)
    base = checkpoint_record("before")
    writer.append(base)
    target = tmp_path / "a.txt"
    target.write_bytes(b"before")
    history.track_write(target, b"after", lambda: target.write_bytes(b"after"))

    def interrupted():
        raise Interrupt

    with pytest.raises(Interrupt):
        history.rewind(history.preview(""), "b" * 32, interrupted)
    assert target.read_bytes() == b"before"
    target.write_bytes(b"external")
    with pytest.raises(HistoryError, match="冲突"):
        history.settle()
    assert target.read_bytes() == b"external"
    target.write_bytes(b"before")
    FileHistory(session).settle()
    assert target.read_bytes() == b"after"
    asyncio.run(writer.aclose())


@pytest.mark.parametrize("commit_first", [False, True])
def test_rewind_reopens_a_transaction_after_process_exit(tmp_path, commit_first):
    from zhisway.session import load_session
    from zhisway.tool.file_history import FileHistory

    session = SessionContext.create(tmp_path)
    target = tmp_path / "a.txt"
    target.write_bytes(b"one")
    code = """
import os
import sys
from pathlib import Path
from zhisway.compact.state import SessionContext
from zhisway.llm import Message
from zhisway.session import Record, SessionWriter
from zhisway.session.rewind import checkpoint_record, rewind_record
from zhisway.tool.file_history import FileHistory

root, sid, committed = sys.argv[1:]
session = SessionContext.open(Path(root), sid)
writer = SessionWriter.open(session)
point = checkpoint_record("first")
writer.append(point)
writer.append(Record("message", Message("user", "keep unless committed"), "turn"))
target = Path(root) / "a.txt"
history = FileHistory(session)
history.track_write(target, b"two", lambda: target.write_bytes(b"two"))
def exit_now():
    if committed == "yes":
        writer.append(rewind_record(point.checkpoint_id, "both", "f" * 32))
    os._exit(23)
history.rewind(history.preview(""), "f" * 32, exit_now)
"""
    check = subprocess.run(
        [
            sys.executable,
            "-c",
            code,
            str(tmp_path),
            session.session_id,
            "yes" if commit_first else "no",
        ],
        timeout=10,
        check=False,
    )
    assert check.returncode == 23
    writer = SessionWriter.open(session, existing_only=True)
    assert writer is not None
    FileHistory(session).settle()
    assert target.read_bytes() == (b"one" if commit_first else b"two")
    assert bool(load_session(session).messages) is not commit_first
    asyncio.run(writer.aclose())
