import os
import platform
import subprocess
from hashlib import sha256

import pytest

from zhisway.prompt import assemble_system, build_system_prompt
from zhisway.prompt.environment import gather_environment
from zhisway.prompt.modules import Module, fixed_modules, optional_modules
from zhisway.prompt.reminder import plan_reminder, system_reminder
from zhisway.tool import new_default_registry


def test_stable_prompt_order_and_empty_slots(tmp_path):
    assert [item.priority for item in fixed_modules()] == list(range(10, 71, 10))
    assert build_system_prompt("规则", "索引", "技能目录").endswith(
        "规则\n\n索引\n\n技能目录"
    )
    assert (
        assemble_system(
            [
                Module("late", 30, "乙"),
                Module("empty", 1, ""),
                Module("early", 10, "甲"),
            ]
        )
        == "甲\n\n乙"
    )
    stable = build_system_prompt()
    assert stable == build_system_prompt() and len(stable.split("\n\n")) == 7
    assert "优先" in stable and "read_file" in stable and "编辑前" in stable
    tools = new_default_registry(tmp_path)
    assert "read_file" in tools.get("edit_file").description()
    assert "优先" in tools.get("bash").description()


def test_stable_prompt_accepts_an_additional_ordered_module():
    sections = build_system_prompt().split("\n\n")
    modules = [
        Module("工作约定", 45, " 结束前核对变更。\n"),
        Module("待填约定", 46, " \n\t"),
        *reversed(fixed_modules()),
        *optional_modules(),
    ]
    assert assemble_system(modules).split("\n\n") == [
        *sections[:4],
        "结束前核对变更。",
        *sections[4:],
    ]


def test_empty_optional_modules_preserve_the_system_prompt_snapshot():
    snapshot = "d80e726ccf5557d13dfff566461496f7fabfddd216063b0e5229444da4622d91"

    assert sha256(build_system_prompt("", "").encode()).hexdigest() == snapshot


def test_custom_instructions_and_memory_use_their_reserved_slots():
    assigned = {
        module.name: (module.priority, module.content)
        for module in optional_modules("项目约定", "长期笔记")
    }
    assert assigned["自定义指令"] == (80, "项目约定")
    assert assigned["长期记忆"] == (100, "长期笔记")
    original = build_system_prompt()

    assert build_system_prompt("项目约定", "长期笔记") == (
        original + "\n\n项目约定\n\n长期笔记"
    )
    assert build_system_prompt(memory="长期笔记") == original + "\n\n长期笔记"
    assert build_system_prompt(instructions="项目约定") == original + "\n\n项目约定"


@pytest.mark.parametrize(
    ("section", "guidance"),
    [
        (0, ("命令注入", "XSS", "SQL 注入", "URL")),
        (1, ("<system-reminder>", "工具回执", "提示注入", "拒绝")),
        (2, ("优先编辑已有文件", "抽象", "诊断", "验证")),
        (3, ("删除", "推送", "发送消息", "确认")),
        (4, ("write_file", "edit_file", "old_string", "独立的只读")),
        (5, ("表情符号", "用户明确要求", "文件路径和行号")),
        (6, ("第一次调用工具前", "简短进展", "核验情况")),
    ],
    ids=("identity", "system", "tasks", "actions", "tools", "tone", "output"),
)
def test_stable_prompt_includes_working_guidance(section, guidance):
    sections = build_system_prompt().split("\n\n")
    for phrase in guidance:
        assert phrase in sections[section]


def test_environment_renders_machine_architecture(monkeypatch):
    monkeypatch.setattr(platform, "machine", lambda: "fixture-architecture")
    rendered = gather_environment("0.1.0", "stub").render()
    assert "架构: fixture-architecture" in rendered.splitlines()
    assert "fixture-architecture" not in build_system_prompt()


def test_environment_renders_command_shell(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", "unrelated-login-shell")
    if os.name == "nt":
        executable = tmp_path / "selected-shell.exe"
        executable.touch()
        monkeypatch.setenv("ComSpec", str(executable))
        expected = "selected-shell.exe"
    else:
        expected = "/bin/sh"

    rendered = gather_environment("0.1.0", "stub").render()
    assert f"命令 Shell: {expected}" in rendered.splitlines()
    assert "unrelated-login-shell" not in rendered
    assert str(tmp_path) not in rendered


@pytest.mark.skipif(os.name != "nt", reason="Windows command shell selection")
def test_environment_uses_system_shell_if_comspec_is_unset(tmp_path, monkeypatch):
    system_dir = tmp_path / "System32"
    system_dir.mkdir()
    (system_dir / "cmd.exe").touch()
    monkeypatch.delenv("ComSpec", raising=False)
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    rendered = gather_environment("0.1.0", "stub").render()
    assert "命令 Shell: cmd.exe" in rendered.splitlines()
    assert str(tmp_path) not in rendered


def test_environment_omits_unavailable_command_shell(monkeypatch):
    monkeypatch.setattr(os, "access", lambda *_args: False)
    rendered = gather_environment("0.1.0", "stub").render()
    assert "命令 Shell:" not in rendered


def test_environment_degrades_without_git(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    env = gather_environment("0.1.0", "stub")
    assert env.git_status == ""
    assert env.working_dir == str(tmp_path)
    rendered = env.render()
    assert "0.1.0" in rendered and "stub" in rendered and env.date in rendered
    assert "Git" not in rendered and "stub" not in build_system_prompt()


@pytest.mark.parametrize(
    "error", [FileNotFoundError("git"), subprocess.TimeoutExpired("git", 2)]
)
def test_environment_omits_unavailable_git(tmp_path, monkeypatch, error):
    def unavailable_git(command, *, timeout, **_kwargs):
        assert command[0] == "git" and timeout == 2
        raise error

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(subprocess, "run", unavailable_git)
    env = gather_environment("0.1.0", "stub")
    rendered = env.render()
    assert env.git_status == "" and "Git" not in rendered
    assert str(tmp_path) in rendered and env.platform in rendered
    assert env.date in rendered and "0.1.0" in rendered and "stub" in rendered


def test_plan_reminder_wraps_full_and_short_variants():
    assert system_reminder("测试") == "<system-reminder>\n测试\n</system-reminder>"
    assert "/do" in plan_reminder(True)
    assert "仅用只读工具" in plan_reminder(True)
    assert len(plan_reminder(False)) < len(plan_reminder(True))
    assert plan_reminder(False).endswith("</system-reminder>")
