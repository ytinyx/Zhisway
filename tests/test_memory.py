import asyncio
import json
import os

import pytest
import yaml

from zhisway.llm import ProviderError, StreamEvent, ToolCall, Usage
from zhisway.memory import MemoryManager, TurnSnapshot


class ScriptedProvider:
    def __init__(self, value=None, *, events=None, before=None):
        self.requests = []
        self.before = before
        self.events = (
            events
            if events is not None
            else [
                StreamEvent(text=json.dumps(value, ensure_ascii=False)),
                StreamEvent(usage=Usage(60, 20)),
                StreamEvent(done=True, finish_reason="stop", tool_batch_complete=True),
            ]
        )

    async def stream(self, request):
        self.requests.append(json.loads(request.messages[0].content))
        assert request.tools == []
        if self.before:
            await self.before()
        for event in self.events:
            yield event


def memory(tmp_path, secrets=()):
    return MemoryManager(
        tmp_path / "project", user_home=tmp_path / "user", secrets=secrets
    )


def turn(key="a", user="记住项目发布代号", assistant="青禾"):
    return TurnSnapshot(key, user, assistant)


def change(op="create", kind="project_knowledge", slug="release", **overrides):
    scope = "user" if kind in ("user_preference", "correction_feedback") else "project"
    fields = {"op": op, "scope": scope, "type": kind, "slug": slug}
    if op != "delete":
        fields.update(title="发布", description="发布约定", body="青禾-正文专有")
    return {**fields, **overrides}


def extract(manager, ops, turns=None, window=32_000):
    return asyncio.run(
        manager.extract(ScriptedProvider(ops), window, turns or (turn(),))
    )


def dir_for(root, scope="project"):
    return root / scope / ".zhisway" / "memory"


def read_note(path):
    _, header, body = path.read_text("utf-8").split("---\n", 2)
    return yaml.safe_load(header), body.strip()


def test_note_lifecycle_and_new_session_index(tmp_path):
    mgr = memory(tmp_path, ("demo_secret",))
    kinds = (
        "project_knowledge",
        "reference_material",
        "user_preference",
        "correction_feedback",
    )
    assert extract(mgr, [change(kind=k, body="青禾 demo_secret") for k in kinds]) == {
        "a"
    }
    for k in kinds:
        scope = change(kind=k)["scope"]
        note = dir_for(tmp_path, scope) / f"{k}_release.md"
        header, body = read_note(note)
        assert (
            header["type"] == k
            and header["title"] == "发布"
            and header["description"] == "发布约定"
        )
        assert body == "青禾 [redacted]"
        assert note.name in (note.parent / "MEMORY.md").read_text("utf-8")
    path = dir_for(tmp_path) / "project_knowledge_release.md"
    before, _ = read_note(path)
    assert extract(mgr, [change("update", description="核对日期")]) == {"a"}
    after, _ = read_note(path)
    assert (
        after["created"] == before["created"] and after["updated"] > before["updated"]
    )
    fresh = memory(tmp_path)
    assert "核对日期" in fresh.index_text() and "正文专有" not in fresh.index_text()
    assert "核对日期" in fresh.display_text()
    assert extract(mgr, [change("delete")]) == {"a"}
    assert not path.exists() and path.name not in fresh.index_text()


def test_invalid_batch_preflight_and_empty_results(tmp_path):
    mgr = memory(tmp_path)
    assert extract(mgr, [], (turn(user="今天要吃什么"),)) == {"a"}
    assert mgr.index_text() == ""
    for bad in (
        change(slug="../escape"),
        change(scope="user"),
        change(body="长" * 99_000),
        change(op="rename"),
        {"op": "delete"},
        change("update"),
        change("delete"),
    ):
        assert not extract(mgr, [change(slug="other"), bad])
        assert not (dir_for(tmp_path) / "project_knowledge_other.md").exists()


def test_changed_version_and_concurrent_create_are_preserved(tmp_path):
    mgr = memory(tmp_path)
    assert extract(mgr, [change()]) == {"a"}
    note = dir_for(tmp_path) / "project_knowledge_release.md"

    async def edit():
        note.write_text(
            note.read_text("utf-8").replace("正文专有", "用户改写"), encoding="utf-8"
        )

    provider = ScriptedProvider([change("delete")], before=edit)
    assert not asyncio.run(mgr.extract(provider, 32_000, (turn(),)))
    assert "用户改写" in note.read_text("utf-8")

    async def create():
        await mgr.extract(
            ScriptedProvider([change(slug="race", body="赢家")]), 32_000, (turn(),)
        )

    provider = ScriptedProvider([change(slug="race")], before=create)
    assert not asyncio.run(mgr.extract(provider, 32_000, (turn(),)))
    assert "赢家" in (note.parent / "project_knowledge_race.md").read_text("utf-8")


def test_index_repairs_interrupted_replace(tmp_path, monkeypatch):
    mgr = memory(tmp_path)
    from zhisway.memory import store

    real_write = store.atomic_write_text

    def fail_index(path, content):
        if path.name == "MEMORY.md":
            raise OSError("模拟中断")
        real_write(path, content)

    with monkeypatch.context() as patch:
        patch.setattr(store, "atomic_write_text", fail_index)
        assert not extract(mgr, [change()])
    assert (dir_for(tmp_path) / "project_knowledge_release.md").exists()
    assert "发布约定" in memory(tmp_path).index_text()
    assert "发布约定" in (dir_for(tmp_path) / "MEMORY.md").read_text("utf-8")


def test_memory_directory_escape(tmp_path):
    mgr = memory(tmp_path)
    root = dir_for(tmp_path)
    root.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "MEMORY.md").write_text("逃逸", encoding="utf-8")
    if os.name == "nt":
        import subprocess

        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(root), str(outside)], check=True
        )
    else:
        root.symlink_to(outside, target_is_directory=True)
    assert "逃逸" not in mgr.index_text()
    assert not extract(mgr, [change()])
    assert [p.name for p in outside.iterdir()] == ["MEMORY.md"]


@pytest.mark.parametrize(
    "tail",
    [
        [StreamEvent(err=ProviderError("network"))],
        [StreamEvent(done=True, finish_reason="length", tool_batch_complete=False)],
        [StreamEvent(done=True, finish_reason="max_tokens", tool_batch_complete=False)],
        [
            StreamEvent(
                done=True,
                finish_reason="tool_calls",
                tool_calls=[ToolCall("id", "bad", "{}")],
            )
        ],
        [],
    ],
)
def test_failed_stream_cannot_apply_even_complete_json(tmp_path, tail):
    mgr = memory(tmp_path)
    provider = ScriptedProvider(
        events=[StreamEvent(text=json.dumps([change()])), *tail]
    )
    assert not asyncio.run(mgr.extract(provider, 32_000, (turn(),)))
    assert not mgr.index_text()


def test_real_scoped_recall_filters_ids_before_limit_and_uses_mtime(
    tmp_path, monkeypatch
):
    mgr = memory(tmp_path)
    assert extract(mgr, [change(slug=f"s{i}", body=f"原文{i}") for i in range(6)]) == {
        "a"
    }
    filename = "project_knowledge_s0.md"
    twin = dir_for(tmp_path, "user") / filename
    twin.parent.mkdir(parents=True)
    twin.write_text(
        (dir_for(tmp_path) / filename).read_text("utf-8").replace("原文0", "用户正文"),
        encoding="utf-8",
    )
    from zhisway.memory import recall

    monkeypatch.setattr(recall.time, "time", lambda: 2_000_000_000)
    os.utime(twin, (2_000_000_000 - 86400,) * 2)
    os.utime(dir_for(tmp_path) / filename, (2_000_000_000 - 86401,) * 2)

    def select(ids):
        p = ScriptedProvider({"selected_memories": ids})
        result = asyncio.run(mgr.recall(p, 32_000, "哪份发布说明？"))
        assert p.requests[0]["question"] == "哪份发布说明？"
        assert "原文" not in json.dumps(p.requests[0], ensure_ascii=False)
        return result

    user_id, project_id = "user:" + filename, "project:" + filename
    assert "24 小时" not in select([user_id])
    assert "24 小时" in select([project_id])
    choices = [
        "alien",
        "../escape",
        user_id,
        user_id,
        project_id,
        *[f"project:project_knowledge_s{i}.md" for i in range(1, 6)],
    ]
    text = select(choices)
    assert text.count("用户正文") == 1
    assert all(f"原文{i}" in text for i in range(4))
    assert "原文4" not in text and "原文5" not in text


def test_no_candidates_small_window_and_selector_timeout(tmp_path, monkeypatch):
    mgr = memory(tmp_path)
    provider = ScriptedProvider({"selected_memories": []})
    assert (
        not asyncio.run(mgr.recall(provider, 32_000, "哪个？"))
        and not provider.requests
    )
    assert extract(mgr, [change()]) == {"a"}
    assert not asyncio.run(mgr.recall(provider, 8, "哪个？")) and not provider.requests
    from zhisway.memory import recall

    monkeypatch.setattr(recall, "TIMEOUT_SECONDS", 0.04)
    cancelled = []

    async def wait():
        try:
            await asyncio.sleep(10)
        finally:
            cancelled.append(True)

    provider = ScriptedProvider(before=wait)
    assert not asyncio.run(mgr.recall(provider, 32_000, "哪个？")) and cancelled


def test_external_index_utf8_and_line_limits_across_scopes(tmp_path):
    mgr = memory(tmp_path)
    for scope in ("project", "user"):
        root = dir_for(tmp_path, scope)
        root.mkdir(parents=True)
        (root / "MEMORY.md").write_text((scope + "资料\n") * 150, encoding="utf-8")
    combined = mgr.index_text()
    assert combined.index("project资料") < combined.index("user资料")
    assert len(combined.splitlines()) <= 200 and combined.endswith("(index truncated)")
    (dir_for(tmp_path) / "MEMORY.md").write_text("甲" * 30_000, encoding="utf-8")
    combined = mgr.index_text()
    assert 24_900 < len(combined.encode("utf-8")) <= 25_000
    assert "\ufffd" not in combined and combined.endswith("(index truncated)")


def test_clipped_turns_are_chronological_and_processed_ids_match_request(tmp_path):
    mgr = memory(tmp_path)
    p = ScriptedProvider([])
    turns = (
        turn("long", "甲" * 40_000, "乙" * 40_000),
        turn("short", "永久约定", "青禾"),
        *[turn(str(i), "丙" * 1000, "丁" * 1000) for i in range(100)],
    )
    processed = asyncio.run(mgr.extract(p, 2000, turns))
    sent = p.requests[0]["turns"]
    assert list(dict.fromkeys(row["turn_id"] for row in sent)) == [
        t.turn_id for t in turns if t.turn_id in processed
    ]
    assert "short" in processed and 0 < len(processed) < len(turns)
    if "long" in processed:
        assert "甲" in sent[0]["user"] and "乙" in sent[0]["assistant"]
        assert "truncated" in sent[0]["user"]
    assert "永久约定" in str(sent) and "青禾" in str(sent)


def test_generated_indexes_fit_per_scope_and_display_both_scopes(tmp_path):
    mgr = memory(tmp_path)
    # Each batch is a normal extraction, so its generated index is independently bounded.
    for scope, kind in (
        ("project", "reference_material"),
        ("user", "correction_feedback"),
    ):
        for batch in range(4):
            changes = [
                change(kind=kind, slug=f"s{batch}_{i}", description="长期约定")
                for i in range(52)
            ]
            assert extract(mgr, changes) == {"a"}
        text = (dir_for(tmp_path, scope) / "MEMORY.md").read_text("utf-8")
        assert len(text.splitlines()) <= 200 and text.endswith("(index truncated)")
        assert len(text.encode()) <= 25_000
    assert (
        "reference_material_" in mgr.display_text()
        and "correction_feedback_" in mgr.display_text()
    )
    assert len(mgr.index_text().splitlines()) == 200


def test_recall_reads_recent_200_and_only_whole_entries_fitting_25000_bytes(tmp_path):
    mgr = memory(tmp_path)
    assert extract(
        mgr,
        [
            change(slug="first", body="甲" * 7000),
            change(slug="overflow", body="乙" * 7000),
            change(slug="small", body="小段"),
        ],
    ) == {"a"}
    root = dir_for(tmp_path)
    source = root / "project_knowledge_first.md"
    header, _ = source.read_bytes().split("甲".encode(), 1)
    for i in range(202):
        path = root / f"project_knowledge_extra{i}.md"
        path.write_bytes(header + b"earlier")
        os.utime(path, (1_600_000_000 + i,) * 2)
    p = ScriptedProvider(
        {
            "selected_memories": [
                f"project:project_knowledge_{n}.md"
                for n in ("first", "overflow", "small")
            ]
        }
    )
    text = asyncio.run(mgr.recall(p, 32_000, "细节"))
    candidates = p.requests[0]["candidates"]
    assert len(candidates) == 200 and "project:project_knowledge_extra0.md" not in {
        c["id"] for c in candidates
    }
    assert (
        "甲" * 7000 in text
        and "乙" not in text
        and "小段" in text
        and len(text.encode()) <= 25_000
    )


def test_snapshot_detects_same_content_replacement(tmp_path):
    mgr = memory(tmp_path)
    assert extract(mgr, [change()]) == {"a"}
    root = dir_for(tmp_path)
    note = root / "project_knowledge_release.md"

    async def replace():
        new = root / "replacement.tmp"
        new.write_bytes(note.read_bytes())
        new.replace(note)

    p = ScriptedProvider([change("delete")], before=replace)
    assert not asyncio.run(mgr.extract(p, 32_000, (turn(),))) and note.exists()


def test_selector_cancellation_and_truncation_preserve_empty_result(tmp_path):
    mgr = memory(tmp_path)
    assert extract(mgr, [change()]) == {"a"}
    content = '{"selected_memories":["project:project_knowledge_release.md"]}'
    provider = ScriptedProvider(
        events=[
            StreamEvent(text=content),
            StreamEvent(done=True, finish_reason="length"),
        ]
    )
    assert not asyncio.run(mgr.recall(provider, 32_000, "发布"))

    async def cancel():
        started = asyncio.Event()

        async def wait():
            started.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(
            mgr.recall(ScriptedProvider(before=wait), 32_000, "发布")
        )
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())


def test_filename_escape_between_selection_and_open(tmp_path):
    mgr = memory(tmp_path)
    assert extract(mgr, [change()]) == {"a"}
    root = dir_for(tmp_path)
    note = root / "project_knowledge_release.md"
    outside = tmp_path / "outside.md"
    outside.write_text(
        note.read_text("utf-8").replace("青禾-正文专有", "秘密正文"), encoding="utf-8"
    )

    async def replace():
        note.unlink()
        try:
            note.symlink_to(outside)
        except OSError:
            pytest.skip("当前主机不允许创建文件符号链接")

    p = ScriptedProvider(
        {"selected_memories": ["project:" + note.name]}, before=replace
    )
    assert not asyncio.run(mgr.recall(p, 32_000, "发布"))


def test_minimal_excerpts_leave_oversized_turn_pending(tmp_path):
    mgr = memory(tmp_path)
    # Find the first window that fits the short pair on its own.
    p = ScriptedProvider([])
    for window in range(200, 1000, 10):
        if asyncio.run(mgr.extract(p, window, (turn("short", "短", "好"),))):
            break
    else:
        pytest.fail("未能发送短回合")
    turns = (turn("big", "甲" * 5000, "乙" * 5000), turn("short", "短", "好"))
    assert asyncio.run(mgr.extract(p, window, turns)) == {"short"}
    assert p.requests[-1]["turns"] == [
        {"turn_id": "short", "user": "短", "assistant": "好"}
    ]


def test_long_old_turn_keeps_room_for_short_newer_one(tmp_path):
    mgr = memory(tmp_path)
    long = turn("a", "x" * 40_000, "y" * 40_000)
    short = turn("b", "临时问题", "好的")
    for window in range(1070, 1240, 8):
        p = ScriptedProvider([])
        ids = asyncio.run(mgr.extract(p, window, (long, short)))
        assert ids == {"a", "b"}, f"window={window}"


def test_ambiguous_json_operations_are_rejected(tmp_path):
    mgr = memory(tmp_path)
    encoded = json.dumps([change()]).replace(
        '"op": "create"', '"op": "delete", "op": "create"'
    )
    p = ScriptedProvider(
        events=[
            StreamEvent(text=encoded),
            StreamEvent(done=True, finish_reason="end_turn", tool_batch_complete=False),
        ]
    )
    assert not asyncio.run(mgr.extract(p, 32_000, (turn(),)))
    assert not mgr.index_text()


def test_render_entries_with_remaining_agent_budget_preserves_whole_notes(tmp_path):
    mgr = memory(tmp_path)
    assert extract(
        mgr,
        [
            change(slug="large", body="第一段\n\n第三段" * 20),
            change(slug="tiny", body="小段"),
        ],
    ) == {"a"}
    p = ScriptedProvider(
        {
            "selected_memories": [
                "project:project_knowledge_large.md",
                "project:project_knowledge_tiny.md",
            ]
        }
    )
    entries = asyncio.run(mgr.recall_entries(p, 32_000, "发布"))
    assert len(entries) == 2 and "第一段\n\n第三段" in entries[0]
    from zhisway.memory import render_recall

    limited = render_recall(entries, max_bytes=len(entries[1].encode()) + 100)
    assert "小段" in limited and "第一段" not in limited
    assert render_recall(entries, max_bytes=1) == ""


def test_cancelled_extraction_waits_for_started_index_repair(tmp_path, monkeypatch):
    from threading import Event

    from zhisway.memory import store

    mgr = memory(tmp_path)
    assert extract(mgr, [change()]) == {"a"}
    (dir_for(tmp_path) / ".index-dirty").write_text("rebuild\n", encoding="utf-8")
    started, release = Event(), Event()
    write = store.atomic_write_text

    def blocking_write(path, content):
        if path.name == "MEMORY.md":
            started.set()
            release.wait(3)
        write(path, content)

    monkeypatch.setattr(store, "atomic_write_text", blocking_write)

    async def cancel_repair():
        task = asyncio.create_task(mgr.extract(ScriptedProvider([]), 32_000, (turn(),)))
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        try:
            await asyncio.sleep(0.01)
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_repair())
    assert not (dir_for(tmp_path) / ".index-dirty").exists()


def test_generated_index_byte_limit_leaves_notes_available_to_selector(tmp_path):
    mgr = memory(tmp_path)
    assert extract(
        mgr,
        [
            change(slug=f"b{i:02d}", description="界" * 500, body=f"条目{i}")
            for i in range(30)
        ],
    ) == {"a"}
    raw = (dir_for(tmp_path) / "MEMORY.md").read_bytes()
    assert 24_900 < len(raw) <= 25_000 and raw.decode().endswith("(index truncated)")
    name = next(
        f"project_knowledge_b{i:02d}.md"
        for i in range(30)
        if f"project_knowledge_b{i:02d}.md" not in raw.decode()
    )
    p = ScriptedProvider({"selected_memories": ["project:" + name]})
    assert "条目" in asyncio.run(mgr.recall(p, 100_000, "哪个？"))


def test_default_recall_deadline_includes_scanning_time(tmp_path, monkeypatch):
    from threading import Event

    from zhisway.memory import recall

    mgr = memory(tmp_path)
    assert extract(mgr, [change()]) == {"a"}
    scan = recall._candidates
    scanning, release = Event(), Event()

    def delayed_scan(stores):
        scanning.set()
        release.wait(3)
        return scan(stores)

    monkeypatch.setattr(recall, "_candidates", delayed_scan)

    async def advance_clock():
        loop = asyncio.get_running_loop()
        real_clock = loop.time
        elapsed = 0
        monkeypatch.setattr(loop, "time", lambda: real_clock() + elapsed)
        selecting = asyncio.Event()

        async def wait_selector():
            selecting.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(
            mgr.recall(ScriptedProvider(before=wait_selector), 32_000, "发布")
        )
        assert await asyncio.to_thread(scanning.wait, 3)
        elapsed = 6
        release.set()
        await asyncio.wait_for(selecting.wait(), 1)
        assert not task.done()
        elapsed = 8.1
        assert await asyncio.wait_for(task, 0.5) == ""

    asyncio.run(advance_clock())


@pytest.mark.parametrize(
    "alias", ["home", "launch_root", "memory_dir", "missing_memory"]
)
def test_home_scope_collision_keeps_only_user_notes(tmp_path, alias):
    home = tmp_path / "user"
    home.mkdir()
    work = home
    if alias != "home":
        work = tmp_path / "launch"
        link, target = work, home
        if alias == "missing_memory":
            work.mkdir()
            link = work / ".zhisway"
            target = home / ".zhisway"
            target.mkdir()
        if alias == "memory_dir":
            link = work / ".zhisway" / "memory"
            link.parent.mkdir(parents=True)
            target = home / ".zhisway" / "memory"
            target.mkdir(parents=True)
        if os.name == "nt":
            import subprocess

            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True
            )
        else:
            link.symlink_to(target, target_is_directory=True)
    mgr = MemoryManager(work, user_home=home)
    assert extract(mgr, [change(kind="user_preference", body="用户正文")]) == {"a"}
    assert not extract(
        mgr,
        [
            change(kind="user_preference", slug="batch_start"),
            change(body="项目私有正文"),
        ],
    )
    for reader in (mgr, MemoryManager(tmp_path / "other_project", user_home=home)):
        assert reader.index_text().count("user_preference_release.md") == 1
        assert "batch_start" not in reader.index_text()
        p = ScriptedProvider(
            {
                "selected_memories": [
                    "user:user_preference_release.md",
                    "user:project_knowledge_release.md",
                ]
            }
        )
        result = asyncio.run(reader.recall(p, 32_000, "约定"))
        assert [row["id"] for row in p.requests[0]["candidates"]] == [
            "user:user_preference_release.md"
        ]
        assert "用户正文" in result and "项目私有正文" not in result


def test_sensitive_candidate_id_cannot_be_guessed(tmp_path):
    secret = "fake_sensitive"
    seed = memory(tmp_path)
    assert extract(
        seed,
        [
            change(slug=secret, body="仅隐藏候选可见"),
            change(slug="public", body="公开正文"),
        ],
    ) == {"a"}
    mgr = memory(tmp_path, (secret,))
    p = ScriptedProvider(
        {
            "selected_memories": [
                "project:project_knowledge_fake_sensitive.md",
                "project:project_knowledge_public.md",
            ]
        }
    )
    result = asyncio.run(mgr.recall(p, 32_000, "约定"))
    assert "公开正文" in result and "仅隐藏候选可见" not in result
    assert [c["id"] for c in p.requests[0]["candidates"]] == [
        "project:project_knowledge_public.md"
    ]
    # A secret can span the type/slug boundary of a newly proposed filename.
    assert not extract(memory(tmp_path, ("knowledge_new",)), [change(slug="new")])


def test_rebuilt_index_masks_existing_metadata_and_omits_sensitive_filename(tmp_path):
    secret = "fake_sensitive"
    seed = memory(tmp_path)
    assert extract(
        seed,
        [
            change(slug=secret),
            change(slug="visible", title="标题" + secret, description="说明" + secret),
        ],
    ) == {"a"}
    mgr = memory(tmp_path, (secret,))
    assert extract(mgr, [change(slug="next")]) == {"a"}
    raw = (dir_for(tmp_path) / "MEMORY.md").read_text("utf-8")
    assert secret not in raw
    assert "标题[redacted]" in raw and "说明[redacted]" in raw
    assert "project_knowledge_visible.md" in raw and raw.count("](") == 2


@pytest.mark.parametrize(
    "field,value",
    [
        ("title", "不能包含\x07响铃"),
        ("description", "尾部换行\n"),
        ("description", "x" + "\x01" * 1800 + "y"),
        ("title", "不能包含\ufffe"),
    ],
    ids=["bell", "line-ending", "oversized-escaped-line", "not-yaml"],
)
def test_unreadable_metadata_cannot_mark_turn_processed(tmp_path, field, value):
    mgr = memory(tmp_path)
    original = change()
    assert extract(mgr, [original]) == {"a"}
    root = dir_for(tmp_path)
    note = root / "project_knowledge_release.md"
    before = note.read_bytes(), (root / "MEMORY.md").read_bytes()
    assert not extract(mgr, [change("update", **{field: value})])
    assert (note.read_bytes(), (root / "MEMORY.md").read_bytes()) == before
