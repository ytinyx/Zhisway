from pathlib import Path

import pytest

from zhisway.skills import ActiveSkills, Catalog, SkillError, parse_skill


def put(
    root: Path, name: str, description: str, metadata: str = "", body: str = "指令"
) -> Path:
    target = root / ".zhisway" / "skills" / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n{metadata}---\n{body}\n",
        encoding="utf-8",
    )
    return target


def test_project_precedence_and_bad_definition_isolation(tmp_path):
    home, project = tmp_path / "home", tmp_path / "project"
    put(home, "commit", "user commit")
    put(project, "commit", "project commit")
    put(project, "bad", "bad tool", "allowed_tools: [does_not_exist]\n")
    put(project, "help", "shadow")
    catalog = Catalog(project, user_home=home)
    catalog.reload({"read_file", "grep", "glob", "bash"}, {"help"})
    assert [item.name for item in catalog.items()] == ["commit", "review", "test"]
    assert catalog.find("commit").description == "project commit"
    assert {"bad", "help"} <= {item.name for item in catalog.issues}


def test_context_alias_conflict_and_argument_literal(tmp_path):
    directory = put(
        tmp_path, "intro", "introduce", "mode: fork\ncontext: full\n", "$ARGUMENTS"
    )
    skill = parse_skill(directory)
    assert skill.context == "full"
    assert skill.render("a \\line $ARGUMENTS") == "a \\line $ARGUMENTS"
    put(tmp_path, "intro", "introduce", "context: none\nfork_context: full\n")
    with pytest.raises(SkillError, match="context"):
        parse_skill(directory)


def test_directory_tool_rejects_escape_and_keeps_version(tmp_path):
    import json

    directory = put(tmp_path, "local-task", "local")
    (directory / "references").mkdir()
    (directory / "references" / "read.py").write_text("print('ok')", encoding="utf-8")
    tool = {"name": "run", "description": "test", "input_schema": {"type": "object"}}
    (directory / "tool.json").write_text(json.dumps([dict(tool, command=["read.py"])]))
    before = parse_skill(directory)
    (directory / "references" / "read.py").write_text(
        "print('fixed')", encoding="utf-8"
    )
    assert before.version != parse_skill(directory).version
    (directory / "tool.json").write_text(
        json.dumps([dict(tool, command=["../read.py"])])
    )
    with pytest.raises(SkillError, match="入口"):
        parse_skill(directory)


def test_activation_has_an_ordered_version_and_scope(tmp_path):
    directory = put(tmp_path, "local-task", "local", "allowed_tools: [read_file]\n")
    active = ActiveSkills()
    skill = parse_skill(directory)
    active.activate(skill, "first")
    active.begin_turn()
    assert active.allowed is None
    assert "first" in active.render()
    active.activate(skill, "second")
    assert active.allowed == frozenset({"read_file"})
    assert "first" not in active.render()
    assert "second" in active.render()


def test_schema_can_declare_an_object_property_named_ref(tmp_path):
    import json

    directory = put(tmp_path, "review-local", "check")
    (directory / "references").mkdir()
    (directory / "references" / "read.py").write_text("print('ok')", encoding="utf-8")
    (directory / "tool.json").write_text(
        json.dumps(
            {
                "name": "check",
                "description": "Check",
                "command": ["read.py"],
                "input_schema": {
                    "type": "object",
                    "properties": {"$ref": {"type": "string"}},
                },
            }
        ),
        encoding="utf-8",
    )
    assert parse_skill(directory).tools[0].qualified == "skill__review-local__check"
