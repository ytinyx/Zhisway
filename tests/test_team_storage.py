import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from zhisway.teams.mailbox import Mailbox
from zhisway.teams.models import TeamError
from zhisway.teams.persistence import TeamStore
from zhisway.teams.tasks import TaskBoard


def test_team_storage_identity_and_corruption(tmp_path):
    store = TeamStore(tmp_path, "git-root")
    a = store.create("Refactor auth", "lead-one", tmp_path, "refs/heads/main")
    b = store.create("refactor-auth", "lead-two", tmp_path, "refs/heads/main")
    assert (a.slug, b.slug) == ("refactor-auth", "refactor-auth-2")
    assert a.id != b.id and a.backend == "in-process"
    assert TeamStore(tmp_path, "git-root").get(a.slug) == a
    store.path(b.slug).write_text("{", encoding="utf-8")
    reopened = TeamStore(tmp_path, "git-root")
    assert [team.id for team in reopened.list()] == [a.id]
    assert reopened.errors
    for name in ("../victim", "NUL.txt", "path/name", "a" * 129):
        with pytest.raises(TeamError):
            store.create(name, "x", tmp_path, "refs/heads/main")
    assert len(store.create("a" * 40, "x", tmp_path, "refs/heads/main").slug) == 32


def test_task_dependencies_ready_and_single_claim(tmp_path):
    board = TaskBoard(tmp_path / "tasks.json")
    upstream = board.create("API")
    downstream = board.create("Tests", blocked_by=[upstream.id])
    assert board.get(upstream.id).blocks == [downstream.id]
    assert not board.ready(downstream.id)
    with pytest.raises(TeamError):
        board.update(downstream.id, "other", status="completed")
    with pytest.raises(TeamError):
        board.update(upstream.id, "lead", add_blocked_by=["unknown"])
    board.update(upstream.id, "lead", remove_blocks=[downstream.id])
    assert not board.get(downstream.id).blocked_by and not board.get(upstream.id).blocks
    board.update(downstream.id, "lead", add_blocked_by=[upstream.id])
    with pytest.raises(TeamError):
        board.update(upstream.id, "lead", add_blocked_by=[downstream.id])
    board.update(upstream.id, "lead", status="completed")
    assert board.ready(downstream.id)

    def claim(member):
        try:
            return board.update(downstream.id, member, status="in_progress").assignee
        except TeamError:
            return None

    with ThreadPoolExecutor() as executor:
        owners = list(executor.map(claim, ["alice", "bob"]))
    assert sum(bool(owner) for owner in owners) == 1


def test_ten_concurrent_messages_and_selective_ack(tmp_path):
    mailbox = Mailbox(tmp_path)

    def send(index):
        return mailbox.send("alice", "bob", "text", "probe", str(index))

    with ThreadPoolExecutor(max_workers=10) as executor:
        sent = list(executor.map(send, range(10)))
    assert len({message.id for message in sent}) == 10
    assert {message.content for message in mailbox.unread("bob")} == set(
        map(str, range(10))
    )
    mailbox.ack("bob", [sent[0].id])
    assert len(mailbox.unread("bob")) == 9
    assert not mailbox.unread("alice")
    with pytest.raises(TeamError):
        mailbox.unread("../bob")


def test_live_mailbox_lock_releases_on_process_exit(tmp_path):
    box = Mailbox(tmp_path)
    first = box.send("lead", "alice", "text", "before", "keep")
    script = """
import sys
import time
from pathlib import Path
from zhisway.storage import try_file_lock

lock = try_file_lock(Path(sys.argv[1]))
assert lock is not None
print("locked", flush=True)
time.sleep(30)
"""
    with subprocess.Popen(
        [sys.executable, "-c", script, str(box.directory / "alice.lock")],
        stdout=subprocess.PIPE,
        text=True,
    ) as holder:
        try:
            assert holder.stdout.readline().strip() == "locked"
            time.sleep(10.1)
            with pytest.raises(TeamError, match="重试"):
                box.send("lead", "alice", "text", "blocked", "must wait")
            assert holder.poll() is None
            assert [item.id for item in box.unread("alice")] == [first.id]
        finally:
            if holder.poll() is None:
                holder.kill()
            holder.wait(timeout=5)
    second = box.send("lead", "alice", "text", "after", "keep")
    assert [item.id for item in Mailbox(tmp_path).unread("alice")] == [
        first.id,
        second.id,
    ]


def test_atomic_team_write_retries_temporary_windows_sharing_violation(
    tmp_path, monkeypatch
):
    from zhisway.teams import persistence

    original = persistence.atomic_write_text
    attempts = []

    def replace(path, data):
        attempts.append(path)
        if len(attempts) == 1:
            error = PermissionError("destination is open for reading")
            error.winerror = 5
            raise error
        original(path, data)

    monkeypatch.setattr(persistence, "atomic_write_text", replace)
    path = tmp_path / "config.json"
    persistence.write(path, {"state": "cleanup_pending"})
    assert persistence.read(path) == {"state": "cleanup_pending"}
    assert attempts == [path, path]


def test_windows_extended_prefix_on_same_lock_is_not_redirect(tmp_path, monkeypatch):
    import os

    import pytest

    from zhisway.teams.persistence import safe_path

    if os.name != "nt":
        pytest.skip("Windows uses extended path prefixes")
    original = type(tmp_path).resolve
    target = tmp_path / "mailbox" / "bob.lock"

    def extended(path, *args, **kwargs):
        if path == target:
            return type(path)("\\\\?\\" + str(target))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), "resolve", extended)
    assert safe_path(target) == target
