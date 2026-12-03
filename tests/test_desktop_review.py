import json
import os
from pathlib import Path
from threading import Event

import pytest

from zhisway.llm import StreamEvent, ToolCall
from zhisway.tool.file_history import FileHistory

pytest.importorskip("fastapi")

from desktop_support import configure, new_session, poll, register, submit
from test_desktop_lifecycle import client, model  # noqa: F401


def pending(http, run):
    return poll(
        http, run, lambda value: value["pending"] or value["status"] == "finished"
    )


def finished(http, run):
    return poll(http, run, lambda value: value["status"] == "finished")


def decide(http, run, approval, choice):
    return http.post(run + "/approvals/" + approval["id"], json={"decision": choice})


def test_only_committed_files_become_changes(tmp_path, model):  # noqa: F811
    configure(tmp_path)
    (tmp_path / "before.txt").write_text("existing", encoding="utf8")
    with client() as http:
        base = register(http, tmp_path)
        session = new_session(http, base)
        run = submit(http, session, "edit fixture")
        snapshot = pending(http, run)
        assert snapshot["changes"] == []
        approval = snapshot["pending"][0]
        assert decide(http, run, approval, "allow").status_code == 200
        assert decide(http, run, approval, "allow").status_code == 200
        snapshot = finished(http, run)
        (change,) = snapshot["changes"]
        assert change["path"] == "created.txt" and change["kind"] == "added"
        assert change["added"] == 1 and change["removed"] == 0
        assert (tmp_path / change["path"]).read_text() == "fixture output"
        assert (
            sum(event["type"] == "file.change" for event in snapshot["timeline"]) == 0
        )
        (receipt,) = [
            event for event in snapshot["timeline"] if event["type"] == "tool.end"
        ]
        assert receipt["result"]["status"] == "succeeded"
        assert http.get(session).json()["activity_run_id"] == snapshot["id"]

        other = new_session(http, base, "other")
        run2 = submit(http, other, "edit fixture")
        request = pending(http, run2)["pending"][0]
        assert decide(http, run2, request, "deny").status_code == 200
        denied = finished(http, run2)
        assert denied["changes"] == []
        assert [
            event["result"]["status"]
            for event in denied["timeline"]
            if event["type"] == "tool.end"
        ] == ["denied"]
        assert http.get(run).json()["changes"][0]["path"] == "created.txt"


def test_stopped_approval_is_invalid_and_has_no_changes(tmp_path, model):  # noqa: F811
    configure(tmp_path)
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "edit stopped")
        approval = pending(http, run)["pending"][0]
        assert http.post(run + "/stop").status_code == 200
        assert decide(http, run, approval, "allow").status_code == 409
        result = finished(http, run)
        assert result["outcome"] == "cancelled"
        assert result["changes"] == []
        assert not (tmp_path / "created.txt").exists()


@pytest.mark.parametrize("when", ["before_replace", "after_commit"])
def test_stop_at_file_transaction_boundary(tmp_path, model, monkeypatch, when):  # noqa: F811
    configure(tmp_path)
    hit = Event()
    release = Event()
    if when == "before_replace":
        original = FileHistory._begin

        def pause(history, record):
            original(history, record)
            if record["kind"] == "write":
                hit.set()
                assert release.wait(10)

        monkeypatch.setattr(FileHistory, "_begin", pause)
    else:
        original = FileHistory._settle_local

        def pause(history, on_commit=None):
            original(history, on_commit)
            if on_commit is not None:
                hit.set()
                assert release.wait(10)

        monkeypatch.setattr(FileHistory, "_settle_local", pause)

    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "edit held")
        try:
            approval = pending(http, run)["pending"][0]
            assert decide(http, run, approval, "allow").status_code == 200
            assert hit.wait(10)
            assert http.post(run + "/stop").json()["status"] == "stopping"
            poll(http, run, lambda value: value["status"] == "stopping")
        finally:
            release.set()
        end = finished(http, run)
        committed = when == "after_commit"
        assert end["outcome"] == "cancelled"
        assert bool(end["changes"]) == committed
        assert (tmp_path / "created.txt").exists() == committed


def command(name, call, **args):
    return StreamEvent(
        tool_calls=[ToolCall(call, name, json.dumps(args))],
        done=True,
        finish_reason="tool_calls",
    )


def stub(monkeypatch, actions):
    from desktop_support import ScriptedModel

    class ScriptedTurn(ScriptedModel):
        async def stream(self, request):
            self.requests.append(request)
            index = len(self.requests) - 1
            if index < len(actions):
                action = actions[index]
                yield action() if callable(action) else action
            else:
                yield StreamEvent(text="complete", done=True, finish_reason="stop")

    provider = ScriptedTurn()
    monkeypatch.setattr(
        "zhisway.application.session.new_provider", lambda *a, **kw: provider
    )
    return provider


def complete_with_decisions(http, run):
    while (snap := pending(http, run))["status"] != "finished":
        assert decide(http, run, snap["pending"][0], "allow").status_code == 200
    return snap


def test_net_changes_and_external_version_discontinuity(tmp_path, monkeypatch):
    configure(tmp_path)
    (tmp_path / "existing.txt").write_text("BASE", encoding="utf8")
    (tmp_path / "other.txt").write_text("PRESERVED", encoding="utf8")
    (tmp_path / "outside-turn.txt").write_text("EXTERNAL", encoding="utf8")

    def external():
        (tmp_path / "other.txt").write_text("OUTSIDE", encoding="utf8")
        return command("read_file", "read-changed", path="other.txt")

    stub(
        monkeypatch,
        [
            command("write_file", "new-f", path="new.txt", content="FIRST"),
            command("read_file", "read-f", path="new.txt"),
            command(
                "edit_file",
                "edit-f",
                path="new.txt",
                old_string="FIRST",
                new_string="LAST",
            ),
            command("read_file", "read-e", path="existing.txt"),
            command(
                "edit_file",
                "edit-e",
                path="existing.txt",
                old_string="BASE",
                new_string="TEMP",
            ),
            command("read_file", "read-e2", path="existing.txt"),
            command(
                "edit_file",
                "edit-e2",
                path="existing.txt",
                old_string="TEMP",
                new_string="BASE",
            ),
            command("read_file", "read-other", path="other.txt"),
            command(
                "edit_file",
                "edit-other",
                path="other.txt",
                old_string="PRESERVED",
                new_string="CHANGED",
            ),
            external,
            command(
                "edit_file",
                "edit-other2",
                path="other.txt",
                old_string="OUTSIDE",
                new_string="FINAL",
            ),
        ],
    )
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "aggregate")
        result = complete_with_decisions(http, run)
        assert result["outcome"] == "success"
        changes = {item["path"]: item for item in result["changes"]}
        assert set(changes) == {"new.txt", "other.txt"}
        assert changes["new.txt"]["steps"] == 2
        assert [line["text"] for line in changes["new.txt"]["rows"]] == ["LAST"]
        assert changes["other.txt"]["preview"] == "discontinuous"
        assert changes["other.txt"]["rows"] == []
        assert (tmp_path / "existing.txt").read_text() == "BASE"
        assert (tmp_path / "other.txt").read_text() == "FINAL"
        assert (tmp_path / "outside-turn.txt").read_text() == "EXTERNAL"
        events = http.get(run + "/events").text
        assert '"change": null' in events and "discontinuous" in events
        assert (
            "file.change"
            not in http.get(
                run + "/events", headers={"Last-Event-ID": str(result["last_seq"])}
            ).text
        )


def test_command_coverage_depends_on_start_not_approval(tmp_path, monkeypatch):
    configure(tmp_path)
    code = (
        "echo touched > shell.txt & exit /b 7"
        if os.name == "nt"
        else "echo touched > shell.txt; exit 7"
    )
    for outcome in ("deny", "allow"):
        provider = stub(monkeypatch, [command("bash", outcome, command=code)])
        with client() as http:
            session = new_session(http, register(http, tmp_path))
            run = submit(http, session, "command demo")
            request = pending(http, run)["pending"][0]
            assert Path(request["operation_dir"]) == tmp_path
            assert not (tmp_path / "shell.txt").exists()
            assert decide(http, run, request, outcome).status_code == 200
            end = finished(http, run)
            receipt = next(
                event["result"]
                for event in end["timeline"]
                if event["type"] == "tool.end"
            )
            assert end["changes"] == []
            assert end["changes_incomplete"] is (outcome == "allow")
            assert receipt["status"] == ("denied" if outcome == "deny" else "failed")
            if outcome == "allow":
                assert receipt["exit_code"] == 7
                assert (tmp_path / "shell.txt").read_text().strip() == "touched"
            assert len(provider.requests) == 2


def test_real_versions_are_bounded_and_redacted(tmp_path, monkeypatch):
    configure(tmp_path)
    p = tmp_path / "sensitive.txt"
    p.write_text("local-only-placeholder", encoding="utf8")
    stub(
        monkeypatch,
        [
            command("read_file", "r", path=p.name),
            command("write_file", "w", path=p.name, content="safe replacement"),
            command(
                "write_file", "big", path="oversized.txt", content="x" * (65 * 1024)
            ),
        ],
    )
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "preview")
        end = complete_with_decisions(http, run)
        changes = {item["path"]: item for item in end["changes"]}
        assert changes[p.name]["rows"][0]["text"] == "[redacted]"
        assert changes["oversized.txt"]["preview"] == "unavailable"
        assert changes["oversized.txt"]["rows"] == []
        assert "local-only-placeholder" not in http.get(run + "/events").text
        assert (tmp_path / "oversized.txt").stat().st_size == 65 * 1024


def test_committed_diff_uses_both_line_numbers_and_nearby_context(
    tmp_path, monkeypatch
):
    configure(tmp_path)
    name = "sections.txt"
    middle = "".join(f"共同段落 {index}\n" for index in range(1, 9))
    (tmp_path / name).write_text(
        "标题\n说明\n旧启动\n" + middle + "旧结尾\n后记\n",
        encoding="utf8",
        newline="\n",
    )
    stub(
        monkeypatch,
        [
            command("read_file", "r", path=name),
            command(
                "write_file",
                "w",
                path=name,
                content="标题\n说明\n新启动\n新步骤\n" + middle + "新结尾\n后记\n",
            ),
        ],
    )
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "two changed sections")
        (change,) = complete_with_decisions(http, run)["changes"]
        assert (change["added"], change["removed"], change["truncated"]) == (
            3,
            2,
            False,
        )
        assert [
            (row["kind"], row.get("old_line"), row.get("new_line"), row["text"])
            for row in change["rows"]
        ] == [
            ("context", 1, 1, "标题"),
            ("context", 2, 2, "说明"),
            ("remove", 3, None, "旧启动"),
            ("add", None, 3, "新启动"),
            ("add", None, 4, "新步骤"),
            ("context", 4, 5, "共同段落 1"),
            ("context", 5, 6, "共同段落 2"),
            ("context", 10, 11, "共同段落 7"),
            ("context", 11, 12, "共同段落 8"),
            ("remove", 12, None, "旧结尾"),
            ("add", None, 13, "新结尾"),
            ("context", 13, 14, "后记"),
        ]


def test_committed_long_diff_is_complete_within_serialized_budget(
    tmp_path, monkeypatch
):
    configure(tmp_path)
    huge = tmp_path / "too-many-rows.txt"
    huge.write_text("old\n" * 3900, encoding="utf8", newline="\n")
    content = "".join(f"line {index}\n" for index in range(1, 131))
    stub(
        monkeypatch,
        [
            command("read_file", "r", path=huge.name),
            command("write_file", "huge", path=huge.name, content="new\n" * 3900),
            command("write_file", "normal", path="long.txt", content=content),
        ],
    )
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "large real writes")
        changes = {
            change["path"]: change
            for change in complete_with_decisions(http, run)["changes"]
        }
        capped = changes[huge.name]
        assert capped["added"] == capped["removed"] == 3900
        assert capped["preview"] == "unavailable" and capped["rows"] == []
        ready = changes["long.txt"]
        assert (ready["added"], ready["removed"], ready["truncated"]) == (130, 0, False)
        assert ready["rows"][-1]["new_line"] == 130
        assert ready["rows"][-1]["text"] == "line 130"
        assert len(ready["rows"]) == 130
        assert (tmp_path / "long.txt").read_bytes() == content.encode("utf8")


def test_allowed_write_that_fails_does_not_become_change(tmp_path, model):  # noqa: F811
    configure(tmp_path)
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "edit preflight failure")
        request = pending(http, run)["pending"][0]
        (tmp_path / "created.txt").write_text("external", encoding="utf8")
        assert decide(http, run, request, "allow").status_code == 200
        end = finished(http, run)
        settled = next(
            event for event in end["timeline"] if event["type"] == "approval.settled"
        )
        receipt = next(
            event for event in end["timeline"] if event["type"] == "tool.end"
        )
        assert (
            settled["seq"] < receipt["seq"] and receipt["result"]["status"] == "failed"
        )
        assert end["changes"] == []
        assert (tmp_path / "created.txt").read_text() == "external"


def test_empty_created_file_is_confirmed_without_fake_redaction(tmp_path, monkeypatch):
    configure(tmp_path)
    stub(monkeypatch, [command("write_file", "empty", path="empty.txt", content="")])
    with client() as http:
        session = new_session(http, register(http, tmp_path))
        run = submit(http, session, "empty file")
        end = complete_with_decisions(http, run)
        (change,) = end["changes"]
        assert (change["kind"], change["preview"], change["added"]) == (
            "added",
            "ready",
            0,
        )
        assert (tmp_path / "empty.txt").stat().st_size == 0
