import shutil
import subprocess
from pathlib import Path

import pytest


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.mark.skipif(shutil.which("git") is None, reason="Git unavailable")
def test_loads_local_project_and_user_instructions_in_priority_order(tmp_path):
    from zhisway.instructions import load_instructions

    root = tmp_path / "repo"
    work_dir = root / "src" / "pkg"
    home = tmp_path / "home"
    sources = [
        (work_dir / "ZHISWAY.local.md", "本机覆盖"),
        (work_dir / "ZHISWAY.md", "启动目录指令"),
        (work_dir / "AGENTS.md", "启动目录协作约定"),
        (work_dir / ".zhisway" / "ZHISWAY.md", "启动目录配置内指令"),
        (root / "src" / "AGENTS.md", "上层协作约定"),
        (root / "AGENTS.md", "仓库协作约定"),
        (home / ".zhisway" / "ZHISWAY.md", "用户指令"),
        (home / ".zhisway" / "AGENTS.md", "用户协作约定"),
    ]
    for file, content in sources:
        _write(file, content)
    subprocess.run(
        [
            "git",
            "init",
            "--quiet",
            "--separate-git-dir",
            str(tmp_path / "git"),
            str(root),
        ],
        check=True,
        capture_output=True,
    )
    _write(tmp_path / "AGENTS.md", "仓库外协作约定")
    _write(root / "ZHISWAY.local.md", "仓库根的本机覆盖")

    rendered = load_instructions(work_dir, user_home=home)

    positions = [rendered.index(content) for _, content in sources]
    assert positions == sorted(positions)
    assert "src/pkg/ZHISWAY.local.md" in rendered
    assert "~/.zhisway/AGENTS.md" in rendered
    assert "冲突" in rendered and "优先" in rendered
    assert "仓库外协作约定" not in rendered
    assert "仓库根的本机覆盖" not in rendered


def test_without_git_uses_only_the_startup_directory(tmp_path):
    from zhisway.instructions import load_instructions

    work_dir = tmp_path / "nested"
    _write(tmp_path / "AGENTS.md", "上层哨兵")
    _write(work_dir / "AGENTS.md", "启动目录")

    rendered = load_instructions(work_dir, user_home=tmp_path / "home")

    assert "启动目录" in rendered
    assert "上层哨兵" not in rendered


@pytest.mark.parametrize("marker", ["无效仓库标记", "gitdir: missing-metadata\n", None])
def test_invalid_git_marker_does_not_extend_the_workspace(tmp_path, marker):
    from zhisway.instructions import load_instructions

    parent = tmp_path / "project"
    work_dir = parent / "nested"
    _write(parent / "AGENTS.md", "工作区之外的父层")
    _write(work_dir / "AGENTS.md", "启动目录指令\n@../parent-notes.md")
    _write(parent / "parent-notes.md", "工作区之外的引用")
    if marker is None:
        (parent / ".git").mkdir()
    else:
        _write(parent / ".git", marker)

    rendered = load_instructions(work_dir, user_home=tmp_path / "home")

    assert "启动目录指令" in rendered
    assert "工作区之外" not in rendered
    assert "路径越界" in rendered


@pytest.mark.skipif(shutil.which("git") is None, reason="Git unavailable")
def test_linked_worktree_loads_its_own_root_instructions(tmp_path):
    from zhisway.instructions import load_instructions

    repository = tmp_path / "repo"
    worktree = tmp_path / "工作树"
    subprocess.run(
        ["git", "init", "--quiet", str(repository)], check=True, capture_output=True
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            "-c",
            "user.name=Zhisway",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "--allow-empty",
            "-m",
            "Fixture",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            "worktree",
            "add",
            "--quiet",
            "--detach",
            str(worktree),
        ],
        check=True,
        capture_output=True,
    )
    work_dir = worktree / "subdir"
    _write(repository / "AGENTS.md", "主仓库指令")
    _write(worktree / "AGENTS.md", "真实工作树根指令")
    _write(work_dir / "AGENTS.md", "工作树当前目录指令")

    rendered = load_instructions(work_dir, user_home=tmp_path / "home")

    assert rendered.index("工作树当前目录指令") < rendered.index("真实工作树根指令")
    assert "主仓库指令" not in rendered


def test_keeps_fenced_examples_and_expands_includes_outside_fences(tmp_path):
    from zhisway.instructions import load_instructions

    work_dir = tmp_path / "work"
    home = tmp_path / "home"
    fenced = (
        "~~~~markdown\n"
        "@include guidance with spaces.md\n"
        "~~~\n"
        "@./relative.md\n"
        "~~~~\n"
        "```\n"
        "@./relative.md\n"
        "```\n"
    )
    _write(
        work_dir / "ZHISWAY.md",
        fenced + "@include guidance with spaces.md\n@./relative.md\n"
        f"@include {(work_dir / 'absolute.md').as_posix()}\n",
    )
    _write(work_dir / "guidance with spaces.md", "带空格的文件")
    _write(work_dir / "relative.md", "相对文件")
    _write(work_dir / "absolute.md", "绝对路径")
    _write(home / ".zhisway" / "AGENTS.md", "@~/.zhisway/details/nested.md")
    _write(home / ".zhisway" / "details" / "nested.md", "@../user-note.md")
    _write(home / ".zhisway" / "user-note.md", "用户引用")

    rendered = load_instructions(work_dir, user_home=home)

    assert fenced in rendered
    for expected in ("带空格的文件", "相对文件", "绝对路径", "用户引用"):
        assert rendered.count(expected) == 1


def test_preserves_fenced_examples_inside_a_nested_markdown_list(tmp_path):
    from zhisway.instructions import load_instructions

    fenced = "- 一级\n  - 二级示例\n\n    ```markdown\n    @./guidance.md\n    ```\n"
    (tmp_path / "ZHISWAY.md").write_bytes(
        (fenced + "\n@./guidance.md\n").replace("\n", "\r\n").encode()
    )
    _write(tmp_path / "guidance.md", "真实引用正文")

    rendered = load_instructions(tmp_path, user_home=tmp_path / "home")

    assert fenced.replace("\n", "\r\n") in rendered
    assert rendered.count("真实引用正文") == 1


def test_include_depth_counts_the_top_level_and_rejects_cycles(tmp_path):
    from zhisway.instructions import load_instructions

    _write(tmp_path / "ZHISWAY.md", "第 1 层\n@./2.md\n")
    for depth in range(2, 6):
        _write(tmp_path / f"{depth}.md", f"第 {depth} 层\n@./{depth + 1}.md\n")
    _write(tmp_path / "6.md", "第 6 层")
    _write(tmp_path / "AGENTS.md", "独立来源\n@./loop.md")
    _write(tmp_path / "loop.md", "环路内可见\n@./AGENTS.md")

    rendered = load_instructions(tmp_path, user_home=tmp_path / "home")

    assert "第 5 层" in rendered and "第 6 层" not in rendered
    assert "深度" in rendered and "环路" in rendered
    assert rendered.count("独立来源") == 1
    assert "环路内可见" in rendered


def test_separate_include_branches_can_expand_the_same_file(tmp_path):
    from zhisway.instructions import load_instructions

    _write(tmp_path / "ZHISWAY.md", "@./left.md\n@./right.md")
    _write(tmp_path / "left.md", "左侧\n@./shared.md")
    _write(tmp_path / "right.md", "右侧\n@./shared.md")
    _write(tmp_path / "shared.md", "共享约定")

    rendered = load_instructions(tmp_path, user_home=tmp_path / "home")

    assert "左侧\n共享约定\n右侧\n共享约定" in rendered


def test_rejects_out_of_scope_and_real_configuration_includes(tmp_path):
    from zhisway.instructions import load_instructions

    work_dir = tmp_path / "work"
    home = tmp_path / "home"
    _write(tmp_path / "outside.md", "项目外哨兵")
    _write(home / "outside.md", "用户指令目录外哨兵")
    _write(work_dir / ".zhisway" / "config.yaml", "项目凭据哨兵")
    _write(work_dir / ".zhisway.yaml", "项目 MCP 凭据哨兵")
    _write(home / ".zhisway" / "config.yaml", "用户凭据哨兵")
    _write(
        work_dir / "ZHISWAY.md",
        "@../outside.md\n@./.zhisway/config.yaml\n@./.zhisway.yaml\n",
    )
    _write(home / ".zhisway" / "ZHISWAY.md", "@~/outside.md\n@./config.yaml")

    rendered = load_instructions(work_dir, user_home=home)

    assert "哨兵" not in rendered
    assert rendered.count("越界") == 2
    assert rendered.count("配置") == 3


def test_rejects_linked_sources_outside_scope_and_aliases_of_configs(tmp_path):
    from zhisway.instructions import load_instructions

    work_dir = tmp_path / "work"
    home = tmp_path / "home"
    outside = tmp_path / "outside.md"
    _write(outside, "越界文件哨兵")
    _write(work_dir / "credentials.md", "配置真实目标哨兵")
    _write(
        work_dir / "ZHISWAY.md",
        "@./outside.md\n@./credentials.md\n@./config-link.md",
    )
    (work_dir / ".zhisway").mkdir()
    try:
        (work_dir / "AGENTS.md").symlink_to(outside)
        (work_dir / "outside.md").symlink_to(outside)
        (work_dir / "config-link.md").symlink_to(work_dir / "credentials.md")
        (work_dir / ".zhisway" / "config.yaml").symlink_to(work_dir / "credentials.md")
    except OSError as error:
        pytest.skip(f"无法创建符号链接：{error}")

    rendered = load_instructions(work_dir, user_home=home)

    assert "哨兵" not in rendered
    assert "越界" in rendered and rendered.count("配置") == 2


@pytest.mark.parametrize("config_layer", ["project", "user"])
def test_shares_known_config_targets_between_instruction_scopes(tmp_path, config_layer):
    from zhisway.instructions import load_instructions

    work_dir = tmp_path / "work"
    home = tmp_path / "home"
    scopes = {"project": work_dir, "user": home / ".zhisway"}
    instruction_layer = "user" if config_layer == "project" else "project"
    config = work_dir / ".zhisway" if config_layer == "project" else scopes["user"]
    config.mkdir(parents=True)
    target = scopes[instruction_layer] / "details.md"
    _write(target, "另一层配置内容哨兵")
    _write(scopes[instruction_layer] / "ZHISWAY.md", "@./details.md")
    try:
        (config / "config.yaml").symlink_to(target)
    except OSError as error:
        pytest.skip(f"无法创建符号链接：{error}")

    rendered = load_instructions(work_dir, user_home=home)

    assert "另一层配置内容哨兵" not in rendered
    assert "受保护配置" in rendered


def test_rejects_a_nested_protected_config_path_before_following_its_link(tmp_path):
    from zhisway.instructions import load_instructions

    work_dir = tmp_path / "work"
    target = work_dir / "notes.md"
    config_dir = work_dir / "child" / ".zhisway"
    _write(target, "嵌套配置内容哨兵")
    _write(work_dir / "ZHISWAY.md", "@./child/.zhisway/config.yaml")
    config_dir.mkdir(parents=True)
    try:
        (config_dir / "config.yaml").symlink_to(target)
    except OSError as error:
        pytest.skip(f"无法创建符号链接：{error}")

    rendered = load_instructions(work_dir, user_home=tmp_path / "home")

    assert "嵌套配置内容哨兵" not in rendered
    assert "受保护配置" in rendered


def test_deduplicates_top_level_sources_with_the_same_real_path(tmp_path):
    from zhisway.instructions import load_instructions

    source = tmp_path / "ZHISWAY.md"
    _write(source, "同一实际文件")
    try:
        (tmp_path / "AGENTS.md").symlink_to(source)
    except OSError as error:
        pytest.skip(f"无法创建符号链接：{error}")

    rendered = load_instructions(tmp_path, user_home=tmp_path / "home")

    assert rendered.count("同一实际文件") == 1
    assert "AGENTS.md" not in rendered


def test_skips_missing_and_unreadable_sources_and_diagnoses_bad_includes(tmp_path):
    from zhisway.instructions import load_instructions

    _write(
        tmp_path / "ZHISWAY.md",
        "保留正文\n@./absent.md\n@./binary.md\n@./invalid.md\n@./subdir\n",
    )
    (tmp_path / "AGENTS.md").write_bytes(b"\xff")
    (tmp_path / "ZHISWAY.local.md").touch()
    (tmp_path / "binary.md").write_bytes(b"binary sentinel\x00")
    (tmp_path / "invalid.md").write_bytes(b"\xff")
    (tmp_path / "subdir").mkdir()

    rendered = load_instructions(tmp_path, user_home=tmp_path / "home")

    assert "保留正文" in rendered
    assert "二进制" in rendered and "UTF-8" in rendered and "普通文件" in rendered
    for excluded in ("absent.md", "binary sentinel", "AGENTS.md", "ZHISWAY.local.md"):
        assert excluded not in rendered


def test_returns_empty_string_when_no_layer_has_content(tmp_path):
    from zhisway.instructions import load_instructions

    _write(tmp_path / "AGENTS.md", " \n")

    assert load_instructions(tmp_path, user_home=tmp_path / "home") == ""
