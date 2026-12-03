import asyncio
import json
import os
import shlex
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from test_hook_config import put, rule

from zhisway.hooks.engine import HookEngine, HookScope, HookState
from zhisway.hooks.events import Event


def command(script):
    argv = [sys.executable, str(script)]
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def test_shell_uses_project_cwd_json_stdin_and_approval(tmp_path):
    root, home = tmp_path / "project", tmp_path / "home"
    put(
        root,
        [
            rule(
                "block",
                "PreToolUse",
                action={"type": "shell", "command": command(root / "script.py")},
            )
        ],
    )
    (root / "script.py").write_text(
        "from pathlib import Path\nimport json,sys\na = json.load(sys.stdin)\n"
        "Path('seen.json').write_text(json.dumps(a))\nprint('policy refused fixture', file=sys.stderr)\n"
        "raise SystemExit(2)\n",
        encoding="utf-8",
    )
    engine = HookEngine.load(root, home=home)

    async def scenario():
        state, scope = HookState(), HookScope()
        args = {"tool_name": "write_file", "tool_input": {"path": "guard.py"}}
        assert (
            await engine.dispatch(
                Event.PRE_TOOL_USE, state, scope, "one", "default", **args
            )
            is None
        )
        assert not (root / "seen.json").exists()
        engine.trust.grant(engine.config)
        assert (
            await engine.dispatch(
                Event.PRE_TOOL_USE, state, scope, "one", "plan", **args
            )
            is None
        )
        assert not (root / "seen.json").exists()
        result = await engine.dispatch(
            Event.PRE_TOOL_USE, state, scope, "one", "default", **args
        )
        assert result == "[hook block] policy refused fixture"
        assert json.loads((root / "seen.json").read_text())["tool_input"] == {
            "path": "guard.py"
        }
        (root / "seen.json").unlink()
        (root / ".zhisway/hooks.yaml").write_text("hooks: []", encoding="utf-8")
        assert (
            await engine.dispatch(
                Event.PRE_TOOL_USE, state, scope, "one", "default", **args
            )
            is None
        )
        assert not (root / "seen.json").exists()

    asyncio.run(scenario())


def test_background_once_is_reserved_and_cancel_kills_process(tmp_path):
    root, home = tmp_path / "project", tmp_path / "home"
    script = root / "script.py"
    put(
        home,
        [
            rule(
                "once",
                "PostToolUse",
                action={"type": "shell", "command": command(script)},
                **{"async": True, "only_once": True, "timeout": "4s"},
            )
        ],
    )
    root.mkdir()
    (root / "script.py").write_text(
        "from pathlib import Path\nimport time\n"
        "with open('calls', 'a') as out: out.write('1')\n"
        "time.sleep(1.5)\nPath('too-late').touch()\n",
        encoding="utf-8",
    )
    engine = HookEngine.load(root, home=home)

    async def scenario():
        state, scope = HookState(), HookScope()
        await asyncio.gather(
            *[
                engine.dispatch(Event.POST_TOOL_USE, state, scope, "one", "default")
                for _ in range(5)
            ]
        )
        assert len(state.jobs) == 1
        for _ in range(50):
            if (root / "calls").exists():
                break
            await asyncio.sleep(0.05)
        assert (root / "calls").read_text() == "1"
        await state.cancel_tasks(scope=scope)
        assert not state.jobs
        await asyncio.sleep(1.55)
        assert not (root / "too-late").exists()

    asyncio.run(scenario())


def test_real_http_projection_and_policy(tmp_path):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(
                (
                    self.path,
                    json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                )
            )
            if self.path == "/block":
                value = b'{"decision":"block","reason":"local policy"}'
                self.send_response(200)
            else:
                value = b"{}"
                self.send_response(302)
                self.send_header("Location", "/block")
            self.send_header("Content-Length", str(len(value)))
            self.end_headers()
            self.wfile.write(value)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            home, root = tmp_path / "home", tmp_path
            url = f"http://127.0.0.1:{server.server_port}"
            put(
                home,
                [
                    rule(
                        "redirect",
                        "PreToolUse",
                        action={"type": "http", "url": url + "/redirect"},
                    ),
                    rule(
                        "check",
                        "PreToolUse",
                        action={
                            "type": "http",
                            "url": url + "/block",
                            "include_fields": ["tool_input.path"],
                        },
                    ),
                ],
            )
            engine = HookEngine.load(root, home=home)
            result = asyncio.run(
                engine.dispatch(
                    Event.PRE_TOOL_USE,
                    HookState(),
                    HookScope(),
                    "id",
                    "default",
                    tool_name="write_file",
                    tool_input={"path": "safe.py", "content": "private"},
                )
            )
            assert result == "[hook check] local policy"
            assert [path for path, _ in seen] == ["/redirect", "/block"]
            assert "tool_input" not in seen[0][1]
            assert seen[1][1]["tool_input"] == {"path": "safe.py"}
        finally:
            server.shutdown()
            thread.join()
