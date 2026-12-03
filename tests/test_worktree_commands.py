import asyncio
from pathlib import Path

from test_commands_tui import displayed, make_app
from test_worktree_manager import git
from test_worktree_manager import repo as worktree_repo  # noqa: F401


def test_worktree_commands_use_distinct_checkout_and_keep_archive(request, monkeypatch):
    repo = request.getfixturevalue("worktree_repo")
    app, _, archive = make_app(repo, monkeypatch)

    async def scenario():
        async with app.run_test(size=(100, 32)):
            await app.submit("/help worktree")
            assert "worktree create" in displayed(app)
            await app.submit("/worktree create release/fix")
            tree = repo / ".zhisway" / "worktrees" / "release+fix"
            assert tree.is_dir()
            await app.submit("/worktree list")
            assert "worktree-release+fix" in displayed(app)
            start = Path.cwd()
            await app.submit("/worktree enter release/fix")
            assert app._runtime.session.operation_root == tree
            assert app._runtime.session.session_dir == archive.session_dir
            assert Path.cwd() == start

            (tree / "server.py").write_text("changed")
            await app.submit("/worktree exit --remove")
            assert app._runtime.session.operation_root == tree
            assert tree.exists()
            await app.submit("/worktree exit --remove --discard")
            assert app._runtime.session.operation_root == repo
            assert not tree.exists()
            assert not git(repo, "branch", "--list", "worktree-release+fix")
            await app.submit("/worktree create disposable")
            await app.submit("/worktree remove disposable")
            assert not (repo / ".zhisway" / "worktrees" / "disposable").exists()
            assert not git(repo, "branch", "--list", "worktree-disposable")
            await app.submit("/worktree create ../etc")
            assert "无效" in displayed(app)
            assert not app.conv.messages()

    asyncio.run(scenario())


def test_resume_keeps_selection_and_recovers_missing_tree(request, monkeypatch):
    repo = request.getfixturevalue("worktree_repo")
    app, _, original = make_app(repo, monkeypatch)

    async def scenario():
        async with app.run_test(size=(100, 32)):
            await app.submit("/worktree create alice")
            await app.submit("/worktree enter alice")
            tree = app._runtime.session.operation_root
            await app.submit("保存对话")
            await asyncio.wait_for(app._stream_task, 5)
            await app.submit("/clear")
            assert app._session.operation_root == repo
            await app.submit(f"/session resume {original.session_id}")
            assert app._resume_task is not None, displayed(app)
            await asyncio.wait_for(app._resume_task, 5)
            assert app._session.operation_root == tree
            await app.submit("/clear")
            git(repo, "worktree", "remove", str(tree))
            await app.submit(f"/session resume {original.session_id}")
            assert app._resume_task is not None, displayed(app)
            await asyncio.wait_for(app._resume_task, 5)
            assert app._session.operation_root == repo
            assert not (original.session_dir / "worktree.json").exists()
            assert "已回到原工作目录" in displayed(app)
            await app.submit("/clear")
            (original.session_dir / "worktree.json").write_text("{", encoding="utf-8")
            await app.submit(f"/session resume {original.session_id}")
            assert app._resume_task is not None, displayed(app)
            await asyncio.wait_for(app._resume_task, 5)
            assert app._session.operation_root == repo
            assert not (original.session_dir / "worktree.json").exists()
            assert "已损坏" in displayed(app)

    asyncio.run(scenario())
