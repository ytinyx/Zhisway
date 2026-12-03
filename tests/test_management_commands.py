import pytest

from zhisway.mcp.config import Config, ServerConfig
from zhisway.mcp.manager import Manager
from zhisway.memory import MemoryManager
from zhisway.permission.engine import new_engine
from zhisway.permission.settings import SettingsError, load_settings


def managers(tmp_path):
    return MemoryManager(tmp_path / "project", user_home=tmp_path / "home")


def test_memory_edit_is_versioned_and_updates_recall_source(tmp_path):
    manager = managers(tmp_path)
    note_id = "project:project_knowledge_release.md"
    manager.add_note("project_knowledge", "release", "发布流程\n原始步骤")
    assert "project_knowledge_release.md" in manager.list_files()["project"]
    initial, body = manager.open_note(note_id)
    assert "原始步骤" in body

    manager.save_note(initial, "新的发布步骤")
    assert "发布流程" in manager.index_text()
    updated, body = manager.open_note(note_id)
    assert updated.version != initial.version
    assert body == "新的发布步骤"
    with pytest.raises((OSError, ValueError)):
        manager.save_note(initial, "过期的编辑")
    assert manager.open_note(note_id)[1] == "新的发布步骤"


def test_clear_rejects_stale_extraction_across_instances(tmp_path):
    first = managers(tmp_path)
    second = managers(tmp_path)
    first.add_note("project_knowledge", "release", "旧笔记")
    indexes, notes, generations = first._snapshot()
    assert indexes["project"]
    (seen,) = notes
    assert second.clear_notes("project") == {"project": 1}
    assert first.list_files()["project"] == ["MEMORY.md"]

    late = {
        "op": "create",
        "scope": "project",
        "type": "project_knowledge",
        "slug": "late",
        "title": "晚到结果",
        "description": "清空前发出",
        "body": "不要重新写入",
    }
    first._apply([late], {seen.id: seen}, generations)
    assert first.list_files()["project"] == ["MEMORY.md"]


def test_permission_mutation_preserves_higher_levels_and_other_settings(tmp_path):
    user = tmp_path / "home"
    root = tmp_path / "project"
    (root / ".zhisway").mkdir(parents=True)
    (user / ".zhisway").mkdir(parents=True)
    (user / ".zhisway/settings.yaml").write_text(
        'permissions:\n  deny: ["Write(secret.txt)"]\n', encoding="utf8"
    )
    local = root / ".zhisway/settings.local.yaml"
    local.write_text("default_mode: plan\nother: keep\n", encoding="utf8")
    engine = new_engine(root, user_home=user)

    before = engine.local_settings()
    engine.change_local_rules(before, "allow", "Read(notes.txt)")
    assert len(engine.local.allow) == 1 and len(engine.user.deny) == 1
    with pytest.raises(SettingsError):
        engine.change_local_rules(before, None, "")
    engine.change_local_rules(engine.local_settings(), None, "")
    assert load_settings(local) == {"default_mode": "plan", "other": "keep"}
    assert len(engine.user.deny) == 1 and not engine.local.allow


def test_mcp_status_uses_configuration_without_connecting(tmp_path):
    config = Config({"reader": ServerConfig("stdio", command="fake")})
    manager = Manager(config, tmp_path)

    (status,) = manager.status()
    assert (status.name, status.state, status.discovered) == ("reader", "未连接", 0)
    assert not manager.tools()
