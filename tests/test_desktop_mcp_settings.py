import json

import pytest
from pydantic import ValidationError

from zhisway.desktop_api.mcp_settings import (
    McpServerInput,
    McpSettings,
    McpSettingsError,
)


def test_existing_servers_require_workspace_approval_without_exposing_configuration(
    tmp_path, monkeypatch
):
    home, root, other = (tmp_path / name for name in ("home", "root", "other"))
    for folder in (home, root, other):
        folder.mkdir()
    (home / ".zhisway").mkdir()
    (home / ".zhisway/config.yaml").write_text(
        "mcp_servers:\n  shared:\n    type: stdio\n    command: python\n"
        "  user-only:\n    type: stdio\n    command: python\n",
        encoding="utf-8",
    )
    project = root / ".zhisway.yaml"
    project.write_text(
        "mcp_servers:\n  shared:\n    type: http\n    url: http://localhost:9999/mcp\n"
        "    headers:\n      Authorization: 'Bearer ${DESKTOP_MCP_TOKEN}'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DESKTOP_MCP_TOKEN", "initial-sample-token")
    profile = tmp_path / "profile"
    settings = McpSettings(profile, user_home=home)

    assert [
        {k: v for k, v in row.items() if k != "revision"} for row in settings.list(root)
    ] == [
        {
            "name": "shared",
            "transport": "http",
            "source": "project",
            "enabled": False,
            "target": "localhost",
        },
        {
            "name": "user-only",
            "transport": "stdio",
            "source": "user",
            "enabled": False,
            "target": "python",
        },
    ]
    assert not settings.enabled_config(root).servers
    assert settings.set_enabled(root, "shared", True)[0]["enabled"]
    assert settings.set_enabled(root, "user-only", True)[1]["enabled"]
    assert not settings.enabled_config(other).servers

    reopened = McpSettings(profile, user_home=home)
    assert reopened.enabled_config(root).servers["shared"].headers == {
        "Authorization": "Bearer initial-sample-token"
    }
    assert "initial-sample-token" not in json.dumps(reopened.list(root))
    assert "initial-sample-token" not in next(profile.iterdir()).read_text(
        encoding="utf-8"
    )

    monkeypatch.setenv("DESKTOP_MCP_TOKEN", "rotated-sample-token")
    assert not reopened.list(root)[0]["enabled"]
    assert set(reopened.enabled_config(root).servers) == {"user-only"}
    assert reopened.set_enabled(root, "shared", True)[0]["enabled"]

    project.write_text(
        project.read_text(encoding="utf-8").replace(
            "${DESKTOP_MCP_TOKEN}", "rotated-sample-token"
        ),
        encoding="utf-8",
    )
    assert not reopened.list(root)[0]["enabled"], (
        "the source value changed even though the effective header did not"
    )
    assert not reopened.set_enabled(root, "user-only", False)[1]["enabled"]
    assert not reopened.enabled_config(root).servers


def test_add_uses_desktop_profile_and_rejects_conflicting_server_names(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    project = root / ".zhisway.yaml"
    source = "mcp_servers:\n  demo:\n    type: stdio\n    command: python\n"
    project.write_text(source, encoding="utf-8")
    profile = tmp_path / "profile"
    settings = McpSettings(profile, user_home=tmp_path / "home")
    with pytest.raises(McpSettingsError) as duplicate:
        settings.add(
            root,
            McpServerInput(name="demo", transport="http", url="http://localhost/mcp"),
        )
    assert duplicate.value.status == 409

    added = McpServerInput(
        name="desktop", transport="stdio", command="python", args=["a file.py"]
    )
    desktop_server = {
        "name": "desktop",
        "transport": "stdio",
        "source": "desktop",
        "enabled": False,
        "target": "python",
    }
    result = settings.add(root, added)[1]
    revision = result.pop("revision")
    assert result == desktop_server
    assert not settings.enabled_config(root).servers
    assert settings.set_enabled(root, "desktop", True, revision=revision)[1]["enabled"]
    reopened = McpSettings(profile, user_home=tmp_path / "home")
    assert reopened.enabled_config(root).servers["desktop"].args == ["a file.py"]
    assert project.read_text(encoding="utf-8") == source


def test_confirmation_rejects_changes_after_rendering_settings(tmp_path):
    root = tmp_path / "first"
    other = tmp_path / "other"
    root.mkdir()
    other.mkdir()
    yaml = "mcp_servers:\n  demo:\n    type: http\n    url: https://tools.example.test/mcp?access=private-marker\n"
    config = root / ".zhisway.yaml"
    config.write_text(yaml, encoding="utf-8")
    (other / ".zhisway.yaml").write_text(yaml, encoding="utf-8")
    settings = McpSettings(None, user_home=tmp_path / "home")
    displayed = settings.list(root)[0]
    assert displayed["target"] == "tools.example.test"
    assert "private-marker" not in json.dumps(displayed)

    with pytest.raises(McpSettingsError) as wrong_workspace:
        settings.set_enabled(other, "demo", True, revision=displayed["revision"])
    assert wrong_workspace.value.status == 409
    assert not settings.enabled_config(other).servers

    config.write_text(yaml.replace("/mcp?", "/changed?"), encoding="utf-8")
    with pytest.raises(McpSettingsError) as stale:
        settings.set_enabled(root, "demo", True, revision=displayed["revision"])
    assert stale.value.status == 409
    assert not settings.enabled_config(root).servers

    current = settings.list(root)[0]
    assert current["target"] == displayed["target"]
    assert current["revision"] != displayed["revision"]
    assert settings.set_enabled(root, "demo", True, revision=current["revision"])[0][
        "enabled"
    ]


@pytest.mark.parametrize(
    "url",
    [
        "http://user:secret@localhost/mcp",
        "http://localhost/mcp?token=secret",
        "http://localhost/mcp#fragment",
        "http://localhost:invalid/mcp",
        "file:///a",
        "http://localhost /mcp",
    ],
)
def test_add_http_url_rejects_unsupported_addresses(url):
    with pytest.raises(ValidationError):
        McpServerInput(name="demo", transport="http", url=url)
