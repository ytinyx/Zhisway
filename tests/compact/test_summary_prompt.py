from zhisway.compact.summary_prompt import (
    _SECTION_HEADINGS,
    extract_summary,
    restore_user_section,
)


def test_extracts_last_complete_summary():
    reply = (
        "<analysis>引用 <summary>草稿</summary></analysis>"
        "<summary>青禾\n最终摘要</summary><summary>未闭合"
    )
    assert extract_summary(reply) == "青禾\n最终摘要"


def test_summary_code_example_with_heading_does_not_count_as_a_section():
    sections = list(_SECTION_HEADINGS)
    code = "```markdown\n## 7 待办任务\n````"
    sections[2] += "\n" + code

    restored = restore_user_section("\n".join(sections), ("记住青禾",))

    assert restored is not None
    assert code in restored
    assert "记住青禾" in restored
