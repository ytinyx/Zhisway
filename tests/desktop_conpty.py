"""Use one archive through the desktop service, Windows ConPTY, and desktop again."""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from desktop_support import new_session, poll, register, submit
from fastapi.testclient import TestClient
from worktree_conpty import Driver, sse, wait

from zhisway.desktop_api.app import create_app

DESKTOP = "desktop archive start"
TERMINAL = "terminal archive continuation"
RETURN = "desktop archive returned"


def run_turn(http, session, text):
    route = submit(http, session, text, text)
    snapshot = poll(http, route, lambda value: value["status"] == "finished")
    assert snapshot["outcome"] == "success", snapshot


def verify(entry):
    requests = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, _format, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            users = [
                item["content"]
                for item in request["messages"]
                if item["role"] == "user"
                and item["content"] in {DESKTOP, TERMINAL, RETURN}
            ]
            requests.append(users)
            label = {
                DESKTOP: "DESKTOP_OK",
                TERMINAL: "TERMINAL_OK",
                RETURN: "RESTORED_OK",
            }
            body = sse(label[users[-1]])
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def client():
        return TestClient(
            create_app("fixture"), headers={"Authorization": "Bearer fixture"}
        )

    with TemporaryDirectory(
        prefix="zhisway-cross-entry-", ignore_cleanup_errors=True
    ) as directory:
        project = Path(directory)
        config = project / ".zhisway/config.yaml"
        config.parent.mkdir()
        with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            config.write_text(
                f"""providers:
  - name: Fixture
    protocol: openai
    model: fixture
    api_key: placeholder
    base_url: http://127.0.0.1:{server.server_port}/v1
""",
                encoding="utf8",
            )
            try:
                with client() as http:
                    session = new_session(http, register(http, project))
                    run_turn(http, session, DESKTOP)
                sid = session.rsplit("/", 1)[1]
                archive = project / ".zhisway/sessions" / sid / "conversation.jsonl"
                terminal = Driver(entry, project)
                try:
                    terminal.visible("输入问题")
                    terminal.type("/resume")
                    terminal.visible(DESKTOP)
                    terminal.process.write("\r")
                    terminal.visible("DESKTOP_OK")
                    terminal.type(TERMINAL)
                    wait(lambda: "TERMINAL_OK" in archive.read_text(encoding="utf8"))
                    terminal.type("/exit")
                    wait(lambda: not terminal.process.isalive())
                    assert terminal.process.exitstatus == 0
                finally:
                    if terminal.process.isalive():
                        terminal.process.terminate()
                    terminal.process.close()
                with client() as http:
                    session = register(http, project) + "/" + sid
                    detail = http.get(session).json()
                    assert TERMINAL in [item["content"] for item in detail["history"]]
                    run_turn(http, session, RETURN)
                assert requests == [
                    [DESKTOP],
                    [DESKTOP, TERMINAL],
                    [DESKTOP, TERMINAL, RETURN],
                ]
                assert [
                    path
                    for path in archive.parent.parent.glob("*/conversation.jsonl")
                    if path.stat().st_size
                ] == [archive]
                print(
                    f"{'module' if '-m' in entry else 'console'}: same JSONL, three model requests, desktop ↔ terminal PASS",
                    flush=True,
                )
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
    scripts = root / ".venv/Scripts"
    verify([str(scripts / "zhisway.exe")])
    verify([str(scripts / "python.exe"), "-m", "zhisway"])
