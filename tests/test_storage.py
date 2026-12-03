import subprocess
import sys

import pytest


def test_file_lock_reports_contention_across_processes(tmp_path):
    from zhisway.storage import try_file_lock

    path = tmp_path / "session.lock"
    contender = """
import sys
from pathlib import Path
from zhisway.storage import try_file_lock

lock = try_file_lock(Path(sys.argv[1]))
if lock is None:
    print("busy")
else:
    print("acquired")
    lock.close()
"""
    lock = try_file_lock(path)
    assert lock is not None
    try:
        result = subprocess.run(
            [sys.executable, "-c", contender, str(path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert result.stdout.strip() == "busy"
    finally:
        lock.close()
    lock.close()
    result = subprocess.run(
        [sys.executable, "-c", contender, str(path)],
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.stdout.strip() == "acquired"


def test_atomic_write_replaces_the_destination_with_utf8_text(tmp_path):
    from zhisway.storage import atomic_write_text

    path = tmp_path / "notes.md"
    path.write_bytes(b"old text")

    atomic_write_text(path, "新笔记\n")

    assert path.read_bytes() == "新笔记\n".encode()
    assert list(tmp_path.iterdir()) == [path]


def test_atomic_write_preserves_previous_contents_when_replacement_fails(
    tmp_path, monkeypatch
):
    from zhisway import storage

    path = tmp_path / "notes.md"
    path.write_bytes(b"old text")

    def fail_replace(temporary, destination):
        assert temporary.parent == destination.parent
        raise OSError("injected replace failure")

    monkeypatch.setattr(storage.os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected replace failure"):
        storage.atomic_write_text(path, "新笔记")

    assert path.read_bytes() == b"old text"
    assert list(tmp_path.iterdir()) == [path]
