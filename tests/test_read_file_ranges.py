import asyncio
import json

import pytest

from zhisway.tool import new_default_registry


def test_read_file_returns_pages_with_original_line_numbers(tmp_path):
    path = tmp_path / "长文件.txt"
    path.write_bytes(b"prefix\r\n" * 2000 + "青禾\r\n末行".encode())
    registry = new_default_registry(tmp_path)
    schema = registry.definitions()[0].input_schema
    assert schema["required"] == ["path"]
    assert schema["properties"]["offset"]["default"] == 0
    assert schema["properties"]["limit"]["default"] == 2000

    async def read(offset, limit=None):
        args = {"path": path.name, "offset": offset}
        if limit is not None:
            args["limit"] = limit
        return await registry.execute("read_file", json.dumps(args))

    page = asyncio.run(read(2000, 1))
    assert not page.is_error
    assert page.content == "  2001\t青禾\n[truncated]"
    assert page.file_content == "青禾\r\n"
    assert asyncio.run(read(2001)).content == "  2002\t末行"
    assert asyncio.run(read(2002)).content == ""


def test_read_file_decodes_only_the_requested_page(tmp_path):
    target = tmp_path / "sample.txt"
    target.write_bytes(b"\xff" + b"x" * (512 * 1024) + b"\r\nsecond line\n\xff\n")
    registry = new_default_registry(tmp_path)

    async def read(offset):
        return await registry.execute(
            "read_file", json.dumps({"path": target.name, "offset": offset, "limit": 1})
        )

    result = asyncio.run(read(1))
    assert not result.is_error
    assert result.content == "     2\tsecond line\n[truncated]"
    invalid = asyncio.run(read(2))
    assert invalid.is_error and "UTF-8" in invalid.content


def test_read_file_keeps_paged_output_within_the_utf8_byte_limit(tmp_path):
    path = tmp_path / "large-line.txt"
    path.write_bytes(b"first\n" + "青禾".encode() * 100_000 + b"\nlast")
    registry = new_default_registry(tmp_path)
    result = asyncio.run(
        registry.execute("read_file", json.dumps({"path": path.name, "offset": 1}))
    )
    assert not result.is_error
    assert result.content.startswith("     2\t青禾")
    assert result.content.endswith("\n[truncated]")
    assert len(result.content.encode()) <= 256 * 1024


@pytest.mark.parametrize(
    ("field", "value"),
    [("offset", -1), ("offset", True), ("limit", 0), ("limit", 2001), ("limit", "3")],
)
def test_read_file_rejects_invalid_ranges(tmp_path, field, value):
    path = tmp_path / "sample.txt"
    path.write_bytes(b"sample\n")
    registry = new_default_registry(tmp_path)
    result = asyncio.run(
        registry.execute("read_file", json.dumps({"path": path.name, field: value}))
    )
    assert result.is_error and field in result.content
