import asyncio

from test_worktree_manager import (
    git,
)
from test_worktree_manager import (
    repo as worktree_repo,  # noqa: F401
)

from zhisway.config import WorktreeConfig
from zhisway.worktree.manager import Manager


def test_prepare_local_files_and_clean_cleanup(request):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        settings = repo / ".zhisway" / "settings.local.yaml"
        settings.parent.mkdir()
        settings.write_text("permissions:\n  allow: ['Read']\n")
        (settings.parent / "config.yaml").write_text("fake local credential")
        (repo / ".env").write_text("local fixture")
        (repo / "other.env").write_text("untouched")
        (repo / ".worktreeinclude").write_text(".env\n../other.env\n")
        manager = await Manager.open(repo, WorktreeConfig(copy_ignored=True))
        try:
            tree = await manager.create("agent-a0000001", repo, manual=False)
            assert (tree.path / ".env").read_text() == "local fixture"
            assert (tree.path / ".zhisway" / "settings.local.yaml").exists()
            assert not (tree.path / "other.env").exists()
            assert not (tree.path / ".zhisway" / "config.yaml").exists()
            assert (await manager.cleanup(tree)).removed
            assert settings.exists()
            assert (repo / ".env").exists()

            tree = await manager.create("agent-a0000002", repo, manual=False)
            (tree.path / ".env").write_text("changed")
            assert not (await manager.cleanup(tree)).removed
        finally:
            await manager.close()

    asyncio.run(run())


def test_apply_native_hook_to_one_tree(request):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        (repo / ".husky").mkdir()
        (repo / ".husky" / "post-checkout").write_text(
            '#!/bin/sh\nprintf "ran" > hook-ran\n', encoding="utf-8"
        )
        git(repo, "add", ".husky")
        git(repo, "commit", "-m", "fixture hook")
        git(repo, "config", "extensions.worktreeConfig", "true")
        git(repo, "config", "core.hooksPath", ".husky")
        shared = (repo / ".git/config").read_bytes()
        manager = await Manager.open(repo, WorktreeConfig(configure_git_hooks=True))
        try:
            tree = await manager.create("alice", repo)
            assert (repo / ".git/config").read_bytes() == shared
            assert git(repo, "config", "core.hooksPath") == ".husky"
            assert git(tree.path, "config", "--worktree", "core.hooksPath") == ".husky"
            assert not (tree.path / "hook-ran").exists()
            git(tree.path, "checkout", tree.branch)
            assert (tree.path / "hook-ran").read_text() == "ran"
        finally:
            await manager.close()

    asyncio.run(run())


def test_opt_in_dependency_symlink(request):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        (repo / "node_modules").mkdir()
        git(repo, "config", "core.symlinks", "true")
        manager = await Manager.open(
            repo, WorktreeConfig(symlink_directories=("node_modules",))
        )
        try:
            configured = await manager.create("alice", repo)
            link = configured.path / "node_modules"
            if link.is_symlink():
                assert link.resolve() == repo / "node_modules"
            else:
                assert any("node_modules" in text for text in configured.warnings)
            manager.config = WorktreeConfig()
            default = await manager.create("bob", repo)
            assert not (default.path / "node_modules").exists()
        finally:
            await manager.close()

    asyncio.run(run())


def test_local_settings_does_not_overwrite_tracked_target(request):
    repo = request.getfixturevalue("worktree_repo")

    async def run():
        settings = repo / ".zhisway" / "settings.local.yaml"
        settings.parent.mkdir()
        settings.write_text("permissions: {}\n")
        git(repo, "add", "-f", ".zhisway/settings.local.yaml")
        git(repo, "commit", "-m", "tracked local fixture")
        base = git(repo, "rev-parse", "HEAD")
        git(repo, "rm", "--cached", ".zhisway/settings.local.yaml")
        git(repo, "commit", "-m", "ignore local fixture")
        settings.write_text("permissions:\n  allow: ['Read']\n")
        manager = await Manager.open(repo)
        try:
            tree = await manager.create("older", repo, base=base)
            assert (
                tree.path / ".zhisway" / "settings.local.yaml"
            ).read_text() == "permissions: {}\n"
            assert any("目标文件已存在" in issue for issue in tree.warnings)
        finally:
            await manager.close()

    asyncio.run(run())
