import subprocess

import pytest

from zhisway.prompt import assemble_system, build_system_prompt
from zhisway.prompt.environment import gather_environment
from zhisway.prompt.modules import Module, fixed_modules, optional_modules
from zhisway.prompt.reminder import plan_reminder, system_reminder
from zhisway.tool import new_default_registry


def test_stable_prompt_order_and_empty_slots(tmp_path):
    assert [item.priority for item in fixed_modules()] == list(range(10, 71, 10))
    assert [item.priority for item in optional_modules()] == [80, 90, 100]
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
        Module("工作约定", 45, "结束前核对变更。"),
        Module("待填约定", 46, ""),
        *reversed(fixed_modules()),
        *optional_modules(),
    ]
    assert assemble_system(modules).split("\n\n") == [
        *sections[:4],
        "结束前核对变更。",
        *sections[4:],
    ]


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
    assert len(plan_reminder(False)) < len(plan_reminder(True))
    assert plan_reminder(False).endswith("</system-reminder>")
