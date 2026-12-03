import asyncio
import io
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zipfile import ZipFile

import pytest
from test_commands_tui import make_app

from zhisway.llm import StreamEvent, ToolCall
from zhisway.permission import Mode, Outcome
from zhisway.skills import SkillError
from zhisway.skills.install import fetch_package
from zhisway.skills.service import SkillService
from zhisway.tool import new_default_registry
from zhisway.tui.stream import _agent


def package(note="installed", extra=None):
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr(
            "release/SKILL.md",
            f"---\nname: release\ndescription: Install probe\n---\n{note}\n",
        )
        if extra:
            archive.writestr(extra, "bad")
    return data.getvalue()


@pytest.fixture
def source():
    visits = []
    paths = {
        "/index": (b'<a href="test.zip">Download</a>', "text/html"),
        "/test.zip": (package(), "application/zip"),
        "/bad.zip": (package(extra="../outside.txt"), "application/zip"),
        "/updated.zip": (package("updated"), "application/zip"),
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            visits.append(self.path)
            body, content_type = paths[self.path]
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", visits
        finally:
            server.shutdown()
            thread.join()


def test_path_traversal_fails_before_install(source):
    url, visits = source
    with pytest.raises(SkillError, match="路径"):
        asyncio.run(fetch_package(url + "/bad.zip"))
    assert visits == ["/bad.zip"]


def test_plan_zero_requests_approval_install_reload_and_overwrite(
    source, tmp_path, monkeypatch
):
    url, visits = source
    registry = new_default_registry(tmp_path)
    service = SkillService(tmp_path, registry, user_home=tmp_path / "home")
    app, provider, _ = make_app(
        tmp_path, monkeypatch, registry=registry, skills=service
    )
    approval_counts = []

    async def run(mode, target, outcomes):
        outcomes = iter(outcomes)
        provider.requests.clear()

        async def scripted(request):
            provider.requests.append(request)
            if len(provider.requests) == 1:
                import json

                yield StreamEvent(
                    done=True,
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall(
                            f"install-{len(approval_counts)}-{mode}",
                            "install_skill",
                            json.dumps({"source": url + target}),
                        )
                    ],
                )
            else:
                yield StreamEvent(text="Done", done=True, finish_reason="stop")

        monkeypatch.setattr(provider, "stream", scripted)
        async for event in _agent(app).run(app.conv, "install", mode):
            if event.approval:
                assert not event.approval.allow_forever
                approval_counts.append(len(visits))
                event.approval.respond.set_result(next(outcomes))
        return provider.requests[-1].messages[-1].tool_results[0]

    async def check():
        async with app.run_test():
            assert (await run(Mode.PLAN, "/index", [])).is_error
            assert not visits and not service.catalog.user_directory.exists()
            assert (await run(Mode.BYPASS, "/index", [Outcome.DENY_ONCE])).is_error
            assert not visits
            assert not (
                await run(Mode.DEFAULT, "/index", [Outcome.ALLOW_ONCE])
            ).is_error
            assert visits == ["/index", "/test.zip"] and app._commands.lookup("release")
            assert service.skill("release").body == "installed"
            assert (
                await run(
                    Mode.DEFAULT,
                    "/updated.zip",
                    [Outcome.ALLOW_ONCE, Outcome.DENY_ONCE],
                )
            ).is_error
            assert service.skill("release").body == "installed"
            assert not (
                await run(
                    Mode.DEFAULT,
                    "/updated.zip",
                    [Outcome.ALLOW_ONCE, Outcome.ALLOW_ONCE],
                )
            ).is_error
            assert service.skill("release").body == "updated"
            assert approval_counts == [0, 0, 2, 3, 3, 4]

    asyncio.run(check())
