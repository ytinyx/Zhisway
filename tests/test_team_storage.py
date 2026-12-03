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
    with pytest.raises(TeamError):
        store.create("../", "x", tmp_path, "refs/heads/main")


def test_task_dependencies_ready_and_single_claim(tmp_path):
    board = TaskBoard(tmp_path / "tasks.json")
    upstream = board.create("API")
    downstream = board.create("Tests", blocked_by=[upstream.id])
    assert board.get(upstream.id).blocks == [downstream.id]
    assert not board.ready(downstream.id)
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
