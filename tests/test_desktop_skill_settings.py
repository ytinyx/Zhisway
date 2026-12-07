import io
from pathlib import Path
from zipfile import ZipFile

import pytest

from zhisway.desktop_api.skill_settings import SkillSettings, SkillSettingsError
from zhisway.tool import new_default_registry


def manifest(name="release", detail="release checklist", body="read this first"):
    return f"---\nname: {name}\ndescription: {detail}\n---\n{body}\n".encode()


def write_manifest(root: Path, contents: bytes):
    directory = root / ".zhisway" / "skills" / "release"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_bytes(contents)


def test_skill_catalog_reports_effective_source_and_issues(tmp_path):
    home = tmp_path / "home"
    root = tmp_path / "project"
    write_manifest(home, manifest(detail="from user"))
    write_manifest(root, manifest(detail="from project"))
    invalid = root / ".zhisway" / "skills" / "invalid"
    invalid.mkdir()
    (invalid / "SKILL.md").write_bytes(manifest("help"))

    result = SkillSettings(user_home=home).list(root, new_default_registry(root))

    assert next(item for item in result["skills"] if item["name"] == "release") == {
        "name": "release",
        "description": "from project",
        "source": "project",
        "mode": "inline",
        "context": "none",
        "allowed_tools": [],
    }
    assert {"commit", "test", "review"} <= {item["name"] for item in result["skills"]}
    assert any(item["name"] == "help" for item in result["issues"])


def test_local_install_keeps_preview_in_memory_and_requires_matching_workspace(
    tmp_path,
):
    home = tmp_path / "home"
    root = tmp_path / "project"
    settings = SkillSettings(user_home=home)
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("release/SKILL.md", manifest())
        archive.writestr("release/references/checklist.md", "Local instructions.")

    preview = settings.preview(root, "release.zip", data.getvalue())
    assert preview["files"] == ["SKILL.md", "references/checklist.md"]
    assert preview["name"] == "release"
    assert not home.exists()
    settings.discard(tmp_path / "other", preview["id"])
    with pytest.raises(SkillSettingsError) as missing:
        settings.install(tmp_path / "other", preview["id"])
    assert missing.value.status == 404

    assert settings.install(root, preview["id"]) == {"name": "release"}
    installed = home / ".zhisway" / "skills" / "release"
    assert (installed / "SKILL.md").read_bytes() == manifest()
    assert (installed / "references" / "checklist.md").is_file()
    with pytest.raises(SkillSettingsError):
        settings.install(root, preview["id"])


def test_discard_bad_zip_and_conflicting_install_keep_skill_unchanged(tmp_path):
    home = tmp_path / "home"
    root = tmp_path / "project"
    settings = SkillSettings(user_home=home)
    reviewed = settings.preview(root, "SKILL.md", manifest())
    settings.discard(root, reviewed["id"])
    with pytest.raises(SkillSettingsError):
        settings.install(root, reviewed["id"])
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("SKILL.md", manifest())
        archive.writestr("../outside.md", "invalid")
    with pytest.raises(SkillSettingsError) as invalid:
        settings.preview(root, "malformed.zip", data.getvalue())
    assert invalid.value.status == 422
    assert not home.exists()

    reviewed = settings.preview(root, "SKILL.md", manifest(body="replacement"))
    write_manifest(home, manifest(body="original"))
    with pytest.raises(SkillSettingsError) as conflict:
        settings.install(root, reviewed["id"])
    assert conflict.value.status == 409
    actual = home / ".zhisway" / "skills" / "release" / "SKILL.md"
    assert actual.read_bytes() == manifest(body="original")
    assert not list(actual.parent.parent.glob(".install-*"))
