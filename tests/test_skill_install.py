import asyncio
import io
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zipfile import ZipFile

import httpx
import pytest
from test_commands_tui import make_app

from zhisway.llm import StreamEvent, ToolCall
from zhisway.permission import Mode, Outcome
from zhisway.skills import SkillError
from zhisway.skills.install import InstallStage, fetch_package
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


def test_relative_index_links_follow_same_origin_redirect(tmp_path):
    seen = []

    def routed(request):
        seen.append(request.url.path)
        match request.url.path:
            case "/index":
                return httpx.Response(302, headers={"Location": "/releases/index"})
            case "/releases/index":
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/html"},
                    text='<a href="current.zip">Download</a>',
                )
            case "/releases/current.zip":
                return httpx.Response(200, content=package())
        return httpx.Response(404)

    result = asyncio.run(
        fetch_package(
            "https://public.test/index", transport=httpx.MockTransport(routed)
        )
    )
    assert ("SKILL.md",) in result
    assert seen == ["/index", "/releases/index", "/releases/current.zip"]


def test_overwrite_checks_bytes_even_when_timestamps_match(tmp_path):
    root = tmp_path / "skills"
    stage = InstallStage(
        root,
        {("SKILL.md",): b"---\nname: sample\ndescription: x\n---\nnew"},
        frozenset(),
    )
    original = root / "sample" / "SKILL.md"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"---\nname: sample\ndescription: x\n---\nold")
    try:
        prepared = stage.prepare()
        timestamps = original.stat()
        original.write_bytes(b"---\nname: sample\ndescription: x\n---\nedit"[:-1])
        os.utime(original, ns=(timestamps.st_atime_ns, timestamps.st_mtime_ns))
        with pytest.raises(SkillError, match="变化"):
            stage.publish(prepared)
        assert original.read_bytes().endswith(b"edi")
    finally:
        stage.close()


def test_overwrite_finds_existing_metadata_name_in_custom_directory(tmp_path):
    root = tmp_path / "skills"
    original = root / "user-chosen-folder"
    original.mkdir(parents=True)
    manifest = "---\nname: release\ndescription: A release skill\n---\n"
    (original / "SKILL.md").write_text(manifest + "original", encoding="utf-8")
    stage = InstallStage(
        root, {("SKILL.md",): (manifest + "updated").encode()}, frozenset()
    )
    try:
        prepared = stage.prepare()
        assert prepared.previous is not None
        stage.publish(prepared)
        assert (original / "SKILL.md").read_text(encoding="utf-8").endswith("updated")
        assert not (root / "release").exists()
    finally:
        stage.close()


@pytest.mark.parametrize("host", ["skills.sh", "www.skills.sh"])
def test_skills_directory_uses_canonical_github_api(host):
    import base64

    content = b"---\nname: sample\ndescription: Sample\n---\nFixture\n"
    sha = "a" * 40
    seen = []

    def github(request):
        seen.append(str(request.url))
        if request.url.host != "api.github.com":
            return httpx.Response(200, text="<p>Skill website</p>")
        if request.url.path.endswith("/contents/skills/sample"):
            return httpx.Response(
                200, json=[{"type": "file", "name": "SKILL.md", "sha": sha}]
            )
        if request.url.path.endswith("/git/blobs/" + sha):
            return httpx.Response(
                200,
                json={
                    "encoding": "base64",
                    "content": base64.b64encode(content).decode(),
                },
            )
        return httpx.Response(404)

    installed = asyncio.run(
        fetch_package(
            f"https://{host}/example/sample-repo/sample",
            transport=httpx.MockTransport(github),
        )
    )
    assert installed == {("SKILL.md",): content}
    assert len(seen) == 2 and all(
        url.startswith("https://api.github.com/") for url in seen
    )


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
            plan_receipt = await run(Mode.PLAN, "/index", [])
            assert plan_receipt.is_error and "切回默认模式" in plan_receipt.content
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
