import asyncio
import json
from threading import Event

import pytest

from zhisway.tool import new_default_registry, read_file, write_file


def _arguments(path, **fields):
    return json.dumps({"path": str(path), **fields}, ensure_ascii=False)


@pytest.mark.parametrize(
    ("tool", "fields"),
    [
        ("write_file", {"content": "new"}),
        ("edit_file", {"old_string": "original", "new_string": "new"}),
    ],
)
def test_replacing_existing_file_requires_a_successful_read(tmp_path, tool, fields):
    target = tmp_path / "existing.txt"
    target.write_text("original", encoding="utf-8")
    registry = new_default_registry(tmp_path)

    result = asyncio.run(registry.execute(tool, _arguments(target.name, **fields)))

    assert result.is_error and "read_file" in result.content
    assert target.read_text(encoding="utf-8") == "original"


@pytest.mark.parametrize(
    ("tool", "fields"),
    [
        ("write_file", {"content": "new"}),
        ("edit_file", {"old_string": "original", "new_string": "new"}),
    ],
)
def test_external_changes_require_reading_the_latest_version(tmp_path, tool, fields):
    target = tmp_path / "example.txt"
    target.write_text("original", encoding="utf-8")
    registry = new_default_registry(tmp_path)

    async def replace():
        assert not (await registry.execute("read_file", _arguments(target))).is_error
        target.write_text("original external change", encoding="utf-8")

        stale = await registry.execute(tool, _arguments(target.name, **fields))
        assert stale.is_error and "重新读取" in stale.content
        assert target.read_text(encoding="utf-8") == "original external change"

        assert not (await registry.execute("read_file", _arguments(target))).is_error
        applied = await registry.execute(tool, _arguments(target.name, **fields))
        assert not applied.is_error
        expected = "new" if tool == "write_file" else "new external change"
        assert target.read_text(encoding="utf-8") == expected

    asyncio.run(replace())


def test_own_changes_refresh_the_version_used_by_other_file_tools(tmp_path):
    target = tmp_path / "sub" / "new.txt"
    registry = new_default_registry(tmp_path)

    async def change():
        created = await registry.execute("write_file", _arguments(target, content="a"))
        assert not created.is_error
        edited = await registry.execute(
            "edit_file", _arguments(target, old_string="a", new_string="b")
        )
        assert not edited.is_error
        written = await registry.execute("write_file", _arguments(target, content="c"))
        assert not written.is_error
        assert target.read_text(encoding="utf-8") == "c"

    asyncio.run(change())


@pytest.mark.parametrize("was_present", [False, True])
def test_write_keeps_a_file_changed_while_replacement_is_staged(
    tmp_path, monkeypatch, was_present
):
    target = tmp_path / "pending.txt"
    if was_present:
        target.write_text("original", encoding="utf-8")
    registry = new_default_registry(tmp_path)
    create_tempfile = write_file.NamedTemporaryFile

    def stage_with_external_change(*args, **kwargs):
        target.write_text("external content", encoding="utf-8")
        return create_tempfile(*args, **kwargs)

    async def replace():
        if was_present:
            assert not (
                await registry.execute("read_file", _arguments(target))
            ).is_error
        monkeypatch.setattr(
            write_file, "NamedTemporaryFile", stage_with_external_change
        )
        result = await registry.execute("write_file", _arguments(target, content="new"))
        assert result.is_error and "重新读取" in result.content
        assert target.read_text(encoding="utf-8") == "external content"
        assert list(tmp_path.iterdir()) == [target]

    asyncio.run(replace())


def test_failed_read_does_not_grant_an_overwrite(tmp_path):
    target = tmp_path / "invalid.txt"
    target.write_bytes(b"\xff\n")
    registry = new_default_registry(tmp_path)

    async def replace():
        assert (await registry.execute("read_file", _arguments(target))).is_error
        result = await registry.execute("write_file", _arguments(target, content="new"))
        assert result.is_error and "read_file" in result.content
        assert target.read_bytes() == b"\xff\n"

    asyncio.run(replace())


def test_empty_page_does_not_grant_an_overwrite(tmp_path):
    target = tmp_path / "existing.txt"
    target.write_bytes(b"original\n")
    registry = new_default_registry(tmp_path)

    async def replace():
        empty = await registry.execute("read_file", _arguments(target, offset=1))
        assert not empty.is_error and not empty.content
        result = await registry.execute("write_file", _arguments(target, content="new"))
        assert result.is_error and "read_file" in result.content

    asyncio.run(replace())
    assert target.read_bytes() == b"original\n"


def test_cancelled_read_does_not_grant_an_overwrite(tmp_path, monkeypatch):
    target = tmp_path / "cancelled.txt"
    target.write_text("original", encoding="utf-8")
    registry = new_default_registry(tmp_path)
    original_read = read_file._read_numbered
    release = Event()

    async def replace():
        reading = asyncio.Event()
        loop = asyncio.get_running_loop()

        def pause_read(*args, **kwargs):
            loop.call_soon_threadsafe(reading.set)
            assert release.wait(2)
            return original_read(*args, **kwargs)

        monkeypatch.setattr(read_file, "_read_numbered", pause_read)
        task = asyncio.create_task(registry.execute("read_file", _arguments(target)))
        try:
            await asyncio.wait_for(reading.wait(), 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        finally:
            release.set()
        result = await registry.execute("write_file", _arguments(target, content="new"))
        assert result.is_error and "read_file" in result.content
        assert target.read_text(encoding="utf-8") == "original"

    asyncio.run(replace())
