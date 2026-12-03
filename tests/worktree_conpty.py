import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

import pyte
import yaml
from winpty import PtyProcess
from winpty.enums import Backend

WIDTH = 124
HEIGHT = 64


def wait(examine, limit=12):
    until = time.monotonic() + limit
    while time.monotonic() < until:
        if value := examine():
            return value
        time.sleep(0.04)
    raise AssertionError("ConPTY condition timed out")


def sse(text="", tools=()):
    events = [{"role": "assistant"}]
    if text:
        events.append({"content": text})
    if tools:
        events.append(
            {
                "tool_calls": [
                    {
                        "index": i,
                        "id": ident,
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                    for i, (ident, name, args) in enumerate(tools)
                ]
            }
        )
    choice = [{"index": 0, "delta": part, "finish_reason": None} for part in events]
    choice.append(
        {"index": 0, "delta": {}, "finish_reason": "tool_calls" if tools else "stop"}
    )
    return (
        "".join(
            "data: "
            + json.dumps(
                {
                    "id": "reply",
                    "model": "fixture",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "choices": [item],
                }
            )
            + "\n\n"
            for item in choice
        )
        + "data: [DONE]\n\n"
    ).encode()


class Driver:
    def __init__(self, args, project):
        env = dict(os.environ)
        env["USERPROFILE"] = str(project / "isolated-home")
        env["PYTHONIOENCODING"] = "utf-8"
        self.process = PtyProcess.spawn(
            args,
            cwd=str(project),
            env=env,
            dimensions=(HEIGHT, WIDTH),
            backend=Backend.ConPTY,
        )
        self.data = Queue()
        self.raw = []
        self.screen = pyte.Screen(WIDTH, HEIGHT)
        self.stream = pyte.Stream(self.screen)
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        try:
            while True:
                block = self.process.read(4096)
                if not block:
                    return
                self.raw.append(block)
                self.data.put(block)
        except (EOFError, OSError):
            pass

    def displayed(self):
        try:
            while True:
                self.stream.feed(self.data.get_nowait())
        except Empty:
            return "\n".join(
                "".join(self.screen.buffer[y][x].data for x in range(WIDTH))
                for y in range(HEIGHT)
            )

    def visible(self, marker):
        try:
            wait(lambda: marker in self.displayed())
        except AssertionError:
            raise AssertionError(
                marker
                + "\n"
                + "\n".join(
                    x.rstrip() for x in self.displayed().splitlines() if x.strip()
                )
            ) from None

    def type(self, line):
        time.sleep(0.25)
        for ch in line:
            self.process.write(ch)
            time.sleep(0.025)
        self.visible(line + " ")
        self.process.write("\r")


def git(repo, *args):
    return subprocess.check_output(
        ["git", *args], cwd=repo, text=True, encoding="utf-8"
    ).strip()


def verify(args, label):
    with TemporaryDirectory(prefix=f"zhisway-s13-{label}-") as temporary:
        verify_in(Path(temporary), args, label)


def verify_in(project, args, label):
    git(project, "init", "-b", "main")
    git(project, "config", "user.name", "Fixture")
    git(project, "config", "user.email", "fixture@example.invalid")
    (project / ".gitignore").write_text("/.zhisway/\n", encoding="utf-8")
    (project / "server.py").write_text("baseline\n", encoding="utf-8")
    git(project, "add", ".")
    git(project, "commit", "-m", "fixture")
    local = project / ".zhisway"
    (local / "agents").mkdir(parents=True)
    (local / "agents/writer.md").write_text(
        "---\nname: writer\ndescription: fixture\nisolation: worktree\ntools: [write_file]\n---\nWork on the fixture.\n",
        encoding="utf-8",
    )
    (local / "settings.local.yaml").write_text(
        "permissions:\n  allow: ['Write(child-only.txt)']\n", encoding="utf-8"
    )

    def recorded(marker):
        for archive in (local / "sessions").glob("*/conversation.jsonl"):
            if marker in archive.read_text(encoding="utf-8"):
                return True
        return False

    request_count = []
    release = threading.Event()
    waiting = threading.Event()
    errors = []

    def answer(request):
        messages = request["messages"]
        recent = next(
            item["content"]
            for item in reversed(messages)
            if item["role"] == "user"
            and not item["content"].startswith("<system-reminder>")
        )
        last = messages[-1]
        if recent == "observe root":
            if last["role"] == "tool":
                assert "worktree probe" in last["content"]
                return sse(text="READ_WORKTREE_OK")
            return sse(tools=[("read-real", "read_file", {"path": "server.py"})])
        if recent == "start dirty":
            return sse(
                tools=[
                    (
                        "dirty-main",
                        "agent",
                        {
                            "prompt": "CHILD_DIRTY",
                            "description": "dirty fixture",
                            "subagent_type": "writer",
                        },
                    )
                ]
            )
        if recent.endswith("CHILD_DIRTY"):
            if last["role"] == "tool":
                assert "error" not in last["content"].lower()
                waiting.set()
                assert release.wait(30)
                return sse(text="DIRTY_FINISHED")
            return sse(
                tools=[
                    (
                        "dirty-write",
                        "write_file",
                        {
                            "path": "child-only.txt",
                            "content": "written in child",
                        },
                    )
                ]
            )
        if recent == "new input":
            return sse(text="MAIN_INPUT_OPEN")
        if recent == "notice check":
            assert "DIRTY_FINISHED" in json.dumps(request)
            return sse(text="DIRTY_NOTICE_OK")
        if recent == "start clean":
            if last["role"] == "tool":
                assert "worktree-agent" in last["content"]
                return sse(text="CLEAN_PARENT_OK")
            return sse(
                tools=[
                    (
                        "clean-main",
                        "agent",
                        {
                            "prompt": "CHILD_CLEAN",
                            "description": "clean fixture",
                            "subagent_type": "writer",
                        },
                    )
                ]
            )
        if recent.endswith("CHILD_CLEAN"):
            return sse(text="CLEAN_FINISHED")
        raise AssertionError(f"Unexpected request {recent!r}")

    class Reply(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            try:
                assert urlparse(self.path).path == "/v1/chat/completions"
                request = json.loads(
                    self.rfile.read(int(self.headers["Content-Length"]))
                )
                request_count.append(request)
                body = answer(request)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (OSError, AssertionError) as error:
                errors.append(str(error))
                self.close_connection = True
                self.log_error("fixture failed: %s", error)

    with ThreadingHTTPServer(("127.0.0.1", 0), Reply) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        (local / "config.yaml").write_text(
            yaml.safe_dump(
                {
                    "providers": [
                        {
                            "name": "Fixture",
                            "protocol": "openai",
                            "model": "fixture",
                            "api_key": "placeholder",
                            "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        terminal = Driver(args, project)
        try:
            terminal.visible("输入问题")
            terminal.type("/worktree create ../etc")
            terminal.visible("工作树名称含无效段")
            terminal.type("/worktree create demo/fix")
            terminal.visible("worktree-demo+fix")
            terminal.type("/worktree list")
            tree = local / "worktrees/demo+fix"
            wait(tree.is_dir)
            terminal.type("/worktree enter demo/fix")
            terminal.visible("已进入工作树")
            (tree / "server.py").write_text("worktree probe", encoding="utf-8")
            terminal.type("observe root")
            terminal.visible("READ_WORKTREE_OK")
            terminal.type("/worktree exit --remove")
            terminal.visible("工作树有未提交的变更")
            assert tree.is_dir()
            terminal.type("/worktree exit --remove --discard")
            terminal.visible("已回到原工作目录")
            assert not tree.exists()
            assert not git(project, "branch", "--list", "worktree-demo+fix")
            terminal.type("start dirty")
            assert waiting.wait(12), errors
            terminal.visible("Esc 转后台")
            (dirty,) = (local / "worktrees").glob("agent-*")
            assert (dirty / "child-only.txt").read_text() == "written in child"
            assert not (project / "child-only.txt").exists()
            terminal.process.write("\x1b")
            terminal.visible("子 Agent 已转后台")
            terminal.type("new input")
            wait(lambda: recorded("MAIN_INPUT_OPEN"))
            release.set()
            time.sleep(0.8)
            terminal.type("notice check")
            wait(lambda: recorded("DIRTY_NOTICE_OK"))
            terminal.type("start clean")
            wait(lambda: recorded("CLEAN_PARENT_OK"))
            assert list((local / "worktrees").glob("agent-*")) == [dirty]
            terminal.type("/exit")
            wait(lambda: not terminal.process.isalive())
            assert terminal.process.exitstatus == 0
            (archive,) = (local / "sessions").glob("*/conversation.jsonl")
            rows = [
                json.loads(line)
                for line in archive.read_text(encoding="utf-8").splitlines()
            ]
            (handoff,) = [
                json.loads(item["content"])
                for row in rows
                for item in row.get("tool_results", [])
                if item["tool_call_id"] == "dirty-main"
            ]
            assert handoff["status"] == "moved_to_background"
            assert handoff["task_id"] in json.dumps(request_count)
            assert [
                row["outcome"] for row in rows if row.get("outcome") == "handed_off"
            ]
            assert git(dirty, "branch", "--show-current").startswith("worktree-agent-a")
            assert not errors, errors
            print(
                f"{label}: AC22 PASS ({len(request_count)} loopback requests, exit code 0)",
                flush=True,
            )
        finally:
            release.set()
            if sys.exc_info()[0] is not None:
                for archive in (local / "sessions").glob("*/conversation.jsonl"):
                    print(archive.read_text(encoding="utf-8")[-5000:], flush=True)
                print(
                    "Fixture requests:",
                    [
                        next(
                            (
                                m["content"]
                                for m in reversed(item["messages"])
                                if m["role"] == "user"
                            ),
                            "",
                        )
                        for item in request_count
                    ],
                    "errors:",
                    errors,
                    flush=True,
                )
            if terminal.process.isalive():
                terminal.process.terminate()
            terminal.process.close()
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    project = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
    scripts = project / ".venv/Scripts"
    verify([str(scripts / "zhisway.exe")], "console")
    verify([str(scripts / "python.exe"), "-m", "zhisway"], "module")
