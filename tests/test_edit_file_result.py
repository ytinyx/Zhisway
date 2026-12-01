import asyncio
import json

from zhisway.tool import new_default_registry


def _edit(tmp_path, text, old, new):
    path = tmp_path / "example.txt"
    path.write_bytes(text.encode())
    registry = new_default_registry(tmp_path)

    async def change():
        read = await registry.execute("read_file", json.dumps({"path": path.name}))
        assert not read.is_error
        return await registry.execute(
            "edit_file",
            json.dumps({"path": path.name, "old_string": old, "new_string": new}),
        )

    return asyncio.run(change())


def test_edit_returns_changed_lines_and_numbered_context(tmp_path):
    result = _edit(tmp_path, "一\r\n代号=青禾\r\n末行\r\n", "青禾", "小麦\n新行")

    assert not result.is_error
    lines = result.content.splitlines()
    assert lines[0] == "已编辑 example.txt，替换 1 处"
    assert [line.split() for line in lines[1:]] == [
        ["1", "一"],
        ["-", "2", "代号=青禾"],
        ["+", "2", "代号=小麦"],
        ["+", "3", "新行"],
        ["4", "末行"],
    ]


def test_edit_bounds_the_context_for_a_large_replacement(tmp_path):
    old = "原行" * 50_000 + "\n" + "original\n" * 210
    new = "新行" * 50_000 + "\n" + "replacement\n" * 210
    result = _edit(tmp_path, "before\n" + old + "after\n", old, new)

    assert not result.is_error
    lines = result.content.splitlines()
    assert any(line.startswith("-") and "原行" in line for line in lines)
    assert any(line.startswith("+") and "新行" in line for line in lines)
    assert any(line.endswith("after") for line in lines)
    assert lines[-1] == "[truncated]"
    assert len(lines) <= 201
    assert len(result.content.encode()) <= 256 * 1024
