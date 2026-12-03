"""Windows terminal acceptance against a loopback Chat Completions fixture."""

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from worktree_conpty import Driver, git, sse, wait


def response(uid, tool_name, **args):
    return sse(tools=[(uid, tool_name, args)])


def rows(path):
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]


def verify(project, args, label):
    git(project, "init", "-b", "main")
    git(project, "config", "user.name", "Fixture")
    git(project, "config", "user.email", "fixture@example.invalid")
    (project / ".gitignore").write_text("/.zhisway/\n", encoding="utf-8")
    git(project, "add", ".gitignore")
    git(project, "commit", "-m", "fixture")
    local = project / ".zhisway"
    (local / "agents").mkdir(parents=True)
    for member in ("alice", "bob"):
        (local / f"agents/{member}.md").write_text(
            f"---\nname: {member}\ndescription: fixture\ntools: [write_file]\n"
            + ("plan_mode_required: true\n" if member == "alice" else "")
            + f"---\nTEAM_FIXTURE_{member.upper()}\n",
            encoding="utf-8",
        )
    (local / "settings.local.yaml").write_text(
        "permissions:\n  allow: ['Write(delivery.txt)']\n", encoding="utf-8"
    )
    release = threading.Event()
    waiting = {name: threading.Event() for name in ("alice", "bob")}
    seen = []
    errors = []
    team_path = local / "teams/demo/config.json"

    def team():
        return json.loads(team_path.read_text(encoding="utf-8"))

    def archive(session_id):
        return local / f"sessions/{session_id}/conversation.jsonl"

    def completed(session_id, text):
        return any(
            row.get("content") == text and row.get("outcome") == "success"
            for row in rows(archive(session_id))
        )

    def answer(body):
        messages = body["messages"]
        tools = {item["function"]["name"] for item in body.get("tools", [])}
        ordinary = [
            item
            for item in messages
            if not str(item.get("content")).startswith("<system-reminder>")
        ]
        last = ordinary[-1]
        result = last.get("tool_call_id")
        latest = next(
            item["content"] for item in reversed(ordinary) if item["role"] == "user"
        )
        prompt = "\n".join(
            str(item.get("content") or "")
            for item in messages
            if item["role"] == "system"
        )
        reminders = "\n".join(
            str(item["content"])
            for item in messages
            if str(item.get("content")).startswith("<system-reminder>")
        )
        member = next((n for n in waiting if f"TEAM_FIXTURE_{n.upper()}" in prompt), "")
        seen.append((member, latest, result))
        if member:
            if result == "plan-draft":
                assert "request_id" in last["content"]
                return sse("ALICE_PLAN_SAVED")
            if result == "member-write":
                assert "已" in last["content"], last["content"]
                if member == "alice":
                    return response(
                        "direct-handoff",
                        "team_send_message",
                        to="bob",
                        summary="handoff",
                        message="DIRECT_HANDOFF",
                    )
                return sse("BOB_WRITTEN")
            if result == "direct-handoff":
                assert "delivered_to" in last["content"], last["content"]
                return sse("ALICE_WRITTEN")
            if "plan_response" in reminders:
                assert member == "alice" and "write_file" in tools
                assert any(
                    item.get("tool_call_id") == "plan-draft" for item in messages
                )
                return response(
                    "member-write", "write_file", path="delivery.txt", content=member
                )
            if "DIRECT_HANDOFF" in reminders:
                assert member == "bob"
                assert any(
                    item.get("tool_call_id") == "member-write" for item in messages
                )
                return sse("BOB_HANDOFF")
            if "initial " + member in reminders:
                waiting[member].set()
                assert release.wait(25)
                if member == "alice":
                    assert "write_file" not in tools
                    return response(
                        "plan-draft",
                        "team_send_message",
                        to="lead",
                        type="plan_request",
                        message="deliver in Alice checkout",
                    )
                return response(
                    "member-write", "write_file", path="delivery.txt", content=member
                )
            return sse("MEMBER_IDLE")

        assert "write_file" not in tools
        if latest == "start team":
            if result in ("create-team", "start-alice"):
                name = "alice" if result == "create-team" else "bob"
                assert (
                    '"backend": "in-process"'
                    if result == "create-team"
                    else '"member_id"'
                ) in last["content"]
                return response(
                    "start-" + name,
                    "agent",
                    team_name="demo",
                    name=name,
                    subagent_type=name,
                    description="delegate",
                    prompt="initial " + name,
                )
            if result == "start-bob":
                assert '"member_id"' in last["content"]
                return sse("LEAD_IDLE")
            return response("create-team", "team_create", name="demo")
        if latest == "lead available":
            return sse("LEAD_INPUT_OK")
        if latest.startswith("团队更新"):
            if result == "plan-ok":
                assert "delivered" in last["content"]
                return sse("LEAD_APPROVED")
            if "plan_request" in reminders:
                plan = next(
                    row
                    for line in reminders.splitlines()
                    if line.startswith("{")
                    if (row := json.loads(line))["type"] == "plan_request"
                )
                return response(
                    "plan-ok",
                    "team_send_message",
                    to="alice",
                    type="plan_approval_response",
                    request_id=plan["payload"]["request_id"],
                    approve=True,
                )
            return sse("LEAD_UPDATED")
        if latest == "verify restrictions":
            if result == "forged-write":
                assert "权限" in last["content"], last["content"]
                return response(
                    "forged-bash", "bash", command="git status ; echo bypass"
                )
            if result == "forged-bash":
                assert "受控 Git" in last["content"], last["content"]
                return sse("RESTRICTIONS_OK")
            return response(
                "forged-write", "write_file", path="forged.txt", content="forged"
            )
        if latest in ("integrate alice", "integrate bob"):
            member = latest.split()[-1]
            if result == f"merge-{member}":
                if member == "bob":
                    assert (
                        "delivery.txt" in last["content"] and "冲突" in last["content"]
                    ), last["content"]
                    return sse("CONFLICT_ABORTED")
                return sse("ALICE_INTEGRATED")
            return response(
                f"merge-{member}",
                "bash",
                command=f"git merge worktree-team-demo+{member}",
            )
        return sse("LEAD_OTHER")

    class Reply(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            try:
                result = answer(
                    json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(result)))
                self.end_headers()
                self.wfile.write(result)
            except Exception as error:  # noqa: BLE001
                errors.append(repr(error))
                self.close_connection = True

    with ThreadingHTTPServer(("127.0.0.1", 0), Reply) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        (local / "config.yaml").write_text(
            yaml.safe_dump(
                {
                    "features": {"coordinator_mode": True},
                    "providers": [
                        {
                            "name": "Fixture",
                            "protocol": "openai",
                            "model": "fixture",
                            "api_key": "placeholder",
                            "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        terminal = Driver(args, project)
        try:
            terminal.visible("协调者")
            terminal.type("start team")
            wait(lambda: all(event.is_set() for event in waiting.values()), limit=20)
            config = team()
            lead = config["lead_session"]
            members = config["members"]
            wait(lambda: completed(lead, "LEAD_IDLE"))
            terminal.type("/team list")
            terminal.visible("in-process")
            terminal.type("lead available")
            wait(lambda: completed(lead, "LEAD_INPUT_OK"))
            release.set()
            wait(lambda: completed(lead, "LEAD_APPROVED"), limit=25)
            for name in members:
                checkout = Path(members[name]["path"])
                wait(lambda path=checkout: (path / "delivery.txt").is_file())
                assert (checkout / "delivery.txt").read_text() == name
                assert (
                    git(checkout, "branch", "--show-current") == members[name]["branch"]
                )
                git(checkout, "add", "delivery.txt")
                git(checkout, "commit", "-m", f"deliver {name}")
            assert not (project / "delivery.txt").exists()
            wait(lambda: completed(members["bob"]["session_id"], "BOB_HANDOFF"))
            wait(lambda: completed(members["alice"]["session_id"], "ALICE_WRITTEN"))
            wait(lambda: all(m["status"] == "idle" for m in team()["members"].values()))
            assert any(
                row.get("origin") == "team" and row.get("content") == "LEAD_APPROVED"
                for row in rows(archive(lead))
            )
            assert all(
                tuple(
                    team()["members"][name][key]
                    for key in ("id", "session_id", "tree_id")
                )
                == tuple(member[key] for key in ("id", "session_id", "tree_id"))
                for name, member in members.items()
            )
            terminal.type("verify restrictions")
            wait(lambda: completed(lead, "RESTRICTIONS_OK"))
            assert not (project / "forged.txt").exists()
            terminal.type("integrate alice")
            terminal.visible("允许本次")
            terminal.process.write("\r")
            wait(lambda: completed(lead, "ALICE_INTEGRATED"))
            assert (project / "delivery.txt").read_text() == "alice"
            head = git(project, "rev-parse", "HEAD")
            terminal.type("integrate bob")
            terminal.visible("允许本次")
            terminal.process.write("\r")
            wait(lambda: completed(lead, "CONFLICT_ABORTED"))
            assert git(project, "rev-parse", "HEAD") == head
            assert not git(project, "status", "--porcelain")
            terminal.type("/team kill bob")
            wait(lambda: team()["members"]["bob"]["status"] == "retired")
            terminal.type("/team info demo")
            terminal.visible("worktree-team-demo+bob")
            terminal.type("/team delete demo")
            terminal.visible("检查并清理空闲队员")
            terminal.process.write("\t")
            terminal.process.write("\r")
            wait(lambda: team()["status"] == "cleanup_pending")
            assert not Path(members["alice"]["path"]).exists()
            assert not archive(members["alice"]["session_id"]).exists()
            assert not git(project, "branch", "--list", members["alice"]["branch"])
            assert Path(members["bob"]["path"]).is_dir()
            assert archive(members["bob"]["session_id"]).is_file()
            terminal.type("/exit")
            wait(lambda: not terminal.process.isalive())
            assert terminal.process.exitstatus == 0
            assert not errors, errors
            print(
                f"{label}: AC29/AC30 PASS ({len(seen)} loopback requests, exit code 0)",
                flush=True,
            )
        finally:
            release.set()
            if sys.exc_info()[0] is not None:
                print("requests:", seen, "errors:", errors, flush=True)
                if team_path.exists():
                    print(
                        "team state:",
                        team()["status"],
                        "retained:",
                        team()["retained"],
                        flush=True,
                    )
                print(terminal.displayed(), flush=True)
            if terminal.process.isalive():
                terminal.process.terminate()
            terminal.process.close()
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    os.environ["ZHISWAY_COORDINATOR_MODE"] = "1"
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
    scripts = root / ".venv/Scripts"
    for label, entry in (
        ("console", [str(scripts / "zhisway.exe")]),
        ("module", [str(scripts / "python.exe"), "-m", "zhisway"]),
    ):
        with TemporaryDirectory(
            prefix=f"zhisway-s14-{label}-", ignore_cleanup_errors=True
        ) as path:
            verify(Path(path), entry, label)
