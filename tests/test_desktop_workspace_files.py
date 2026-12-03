import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from zhisway.desktop_api.app import create_app


def register(client, root):
    response = client.post("/v1/workspaces", json={"path": str(root)})
    response.raise_for_status()
    return f"/v1/workspaces/{response.json()['id']}/files"


def test_files_are_read_only_and_bound_to_a_registered_workspace(tmp_path):
    workspace = tmp_path / "project"
    workspace.mkdir()
    (workspace / "a & 项目").mkdir()
    (workspace / "a & 项目" / "hello.txt").write_text("private contents")
    (workspace / "README.md").write_text("another file body")
    (workspace / ".git").mkdir()
    (workspace / ".zhisway").mkdir()
    (workspace / ".zhisway/config.yaml").write_text(
        "providers:\n  - name: test\n    protocol: openai\n    model: test\n"
        "    api_key: test-local-config-secret\n",
        encoding="utf-8",
    )
    (workspace / "test-local-config-secret.txt").touch()
    with TestClient(create_app("host")) as http:
        assert http.get("/v1/workspaces/unknown/files").status_code == 401
        http.headers["Authorization"] = "Bearer host"
        assert http.get("/v1/workspaces/unknown/files").status_code == 404
        target = register(http, workspace)
        response = http.get(target)
        assert response.status_code == 200
        assert response.json() == {
            "entries": [
                {"name": "a & 项目", "path": "a & 项目", "directory": True},
                {"name": "README.md", "path": "README.md", "directory": False},
            ],
            "truncated": False,
        }
        response = http.get(target, params={"directory": "a & 项目"})
        assert response.status_code == 200
        assert response.json() == {
            "entries": [
                {
                    "name": "hello.txt",
                    "path": "a & 项目/hello.txt",
                    "directory": False,
                }
            ],
            "truncated": False,
        }
        assert "private contents" not in response.text
        assert str(tmp_path) not in response.text


def test_file_listing_rejects_protected_or_invalid_directories(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / ".git").mkdir()
    (root / ".zhisway").mkdir()
    (root / "src").mkdir()
    (root / "readme.txt").touch()
    with TestClient(
        create_app("host"), headers={"Authorization": "Bearer host"}
    ) as http:
        target = register(http, root)
        for directory in (
            "../",
            "/",
            "src/..",
            "src//nested",
            ".git",
            ".zhisway",
            "C:/other",
            r"src\nested",
        ):
            error = http.get(target, params={"directory": directory})
            assert error.status_code == 400, directory
            assert error.json()["code"] == "file_directory"
        for directory in ("absent", "readme.txt"):
            error = http.get(target, params={"directory": directory})
            assert error.status_code == 404
            assert error.json()["code"] == "file_directory_missing"


def test_file_listing_ignores_links_and_refuses_to_open_them(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "external.txt").touch()
    (root / "project-dir").mkdir()
    try:
        (root / "external").symlink_to(outside, target_is_directory=True)
        (root / "internal").symlink_to(root / "project-dir", target_is_directory=True)
        (root / "external.txt").symlink_to(outside / "external.txt")
    except OSError:
        pytest.skip("symbolic links are unavailable")

    with TestClient(
        create_app("host"), headers={"Authorization": "Bearer host"}
    ) as http:
        target = register(http, root)
        assert http.get(target).json() == {
            "entries": [
                {"name": "project-dir", "path": "project-dir", "directory": True}
            ],
            "truncated": False,
        }
        for directory in ("external", "internal"):
            error = http.get(target, params={"directory": directory})
            assert error.status_code == 400
            assert error.json()["code"] == "file_directory"


def test_file_listing_caps_and_sorts_visible_entries(tmp_path, monkeypatch):
    from zhisway.desktop_api import workspace_files

    monkeypatch.setattr(workspace_files, "MAX_ENTRIES", 2)
    for folder in ("zebra", "Apple"):
        (tmp_path / folder).mkdir()
    (tmp_path / "Aardvark.txt").touch()
    with TestClient(
        create_app("host"), headers={"Authorization": "Bearer host"}
    ) as http:
        target = register(http, tmp_path)
        result = http.get(target).json()
        assert [item["name"] for item in result["entries"]] == ["Apple", "zebra"]
        assert result["truncated"] is True
        (tmp_path / "Aardvark.txt").unlink()
        assert http.get(target).json()["truncated"] is False
