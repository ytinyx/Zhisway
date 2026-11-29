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


def test_environment_degrades_without_git(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    env = gather_environment("0.1.0", "stub")
    assert env.git_status == ""
    assert env.working_dir == str(tmp_path)
    rendered = env.render()
    assert "0.1.0" in rendered and "stub" in rendered and env.date in rendered
    assert "Git" not in rendered and "stub" not in build_system_prompt()


def test_plan_reminder_wraps_full_and_short_variants():
    assert system_reminder("测试") == "<system-reminder>\n测试\n</system-reminder>"
    assert "/do" in plan_reminder(True)
    assert len(plan_reminder(False)) < len(plan_reminder(True))
    assert plan_reminder(False).endswith("</system-reminder>")
