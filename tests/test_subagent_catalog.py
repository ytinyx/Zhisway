from pathlib import Path

import pytest

from zhisway.config import ConfigError, load
from zhisway.skills.service import SkillService
from zhisway.tool import new_default_registry


def put(root: Path, name: str, metadata: str, body: str = "Role instructions") -> Path:
    path = root / ".zhisway" / "agents" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {name}\ndescription: role\n{metadata}---\n{body}",
        encoding="utf-8",
    )
    return path


def test_catalog_orders_sources_and_recovers_fields(tmp_path, capsys):
    from zhisway.subagent.catalog import Catalog

    root, home = tmp_path / "work", tmp_path / "home"
    put(home, "explore", "permissionMode: dontAsk\n", "personal")
    put(home, "personal", "permissionMode: dontAsk\n")
    put(root, "explore", "permissionMode: dontAsk\nmodel: invalid\n", "project")
    put(root, "bad", "tools: not-a-list\n")
    catalog = Catalog.load(root, home=home, model_names=("haiku",))
    assert {item.name for item in catalog.items()} == {
        "explore",
        "personal",
        "general-purpose",
        "plan",
    }
    assert catalog.find("Explore").body == "project"
    assert catalog.find("explore").permission_mode == "default"
    assert catalog.find("explore").model == "inherit"
    assert catalog.find("personal").permission_mode == "dontAsk"
    assert catalog.find("plan").max_turns == 15
    assert "bad.md" in capsys.readouterr().err


def test_backward_compatible_background_setting(tmp_path):
    path = tmp_path / "conf.yaml"
    providers = (
        "providers: [{name: demo, model: demo, protocol: openai, api_key: foo}]\n"
    )
    path.write_text(providers, encoding="utf-8")
    assert load(path).enable_subagent_background is True
    path.write_text(providers + "enable_subagent_background: false\n", encoding="utf-8")
    assert load(path).enable_subagent_background is False
    path.write_text(
        providers + "enable_subagent_background: 'false'\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="enable_subagent_background"):
        load(path)


def test_subagent_scope_stays_strict(tmp_path):
    from zhisway.subagent.catalog import Catalog
    from zhisway.subagent.scope import scoped_registry

    put(
        tmp_path,
        "one",
        "tools: [read_file, load_skill]\ndisallowedTools: [load_skill]\n",
    )
    catalog = Catalog.load(tmp_path, home=tmp_path / "home")
    tools = new_default_registry(tmp_path)
    SkillService(tmp_path, tools, user_home=tmp_path / "home")
    assert "load_skill" in tools.scoped({"read_file"}).names()
    child = scoped_registry(tools, tmp_path, catalog.find("one"), background=True)
    assert child.names() == {"read_file"}
