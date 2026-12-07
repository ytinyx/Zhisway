import pytest

from zhisway.desktop_api.tool_settings import ToolSettings, ToolSettingsError
from zhisway.storage import try_file_lock
from zhisway.tool import new_default_registry


def test_catalog_lists_actual_builtin_tools(tmp_path):
    settings = ToolSettings(tmp_path)
    registry = new_default_registry(tmp_path)
    rows = {row["name"]: row for row in settings.list()}

    assert rows.keys() == registry.names()
    for name, row in rows.items():
        tool = registry.get(name)
        assert row == {
            "name": name,
            "description": tool.description(),
            "category": tool.category,
            "enabled": True,
        }
    assert settings.disabled() == frozenset()


def test_toggle_persists_and_merges_changes_from_another_process(tmp_path):
    first = ToolSettings(tmp_path)
    second = ToolSettings(tmp_path)
    assert not any(tmp_path.iterdir())

    rows = first.set_enabled("write_file", False)
    assert next(row for row in rows if row["name"] == "write_file")["enabled"] is False
    second.set_enabled("bash", False)
    assert ToolSettings(tmp_path).disabled() == {"write_file", "bash"}

    first.set_enabled("write_file", True)
    assert second.disabled() == {"bash"}


def test_unknown_tool_cannot_change_the_catalog(tmp_path):
    settings = ToolSettings(tmp_path)

    with pytest.raises(ToolSettingsError) as exc:
        settings.set_enabled("mcp__local__ping", False)

    assert exc.value.status == 404
    assert settings.disabled() == frozenset()
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize("content", ["not json", '{"disabled":["unrecognized"]}'])
def test_invalid_settings_do_not_silently_enable_or_overwrite_tools(tmp_path, content):
    path = tmp_path / "tool-settings.json"
    path.write_text(content, encoding="utf-8")
    settings = ToolSettings(tmp_path)

    for get_value in (settings.list, settings.disabled):
        with pytest.raises(ToolSettingsError) as exc:
            get_value()
        assert exc.value.status == 503

    with pytest.raises(ToolSettingsError):
        settings.set_enabled("write_file", True)

    assert path.read_text(encoding="utf-8") == content


def test_locked_settings_leave_the_committed_snapshot_unchanged(tmp_path):
    settings = ToolSettings(tmp_path)
    settings.set_enabled("write_file", False)
    lock = try_file_lock(tmp_path / "tool-settings.lock")
    assert lock is not None
    try:
        with pytest.raises(ToolSettingsError) as exc:
            settings.set_enabled("bash", False)
        assert exc.value.status == 409
        assert settings.disabled() == {"write_file"}
    finally:
        lock.close()
