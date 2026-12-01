from zhisway.compact.summary_prompt import (
    _SECTION_HEADINGS,
    build_summary_prompt,
    extract_summary,
    restore_user_section,
)
from zhisway.llm import Message


def test_summary_request_tells_model_to_return_text_without_tools():
    (message,) = build_summary_prompt([Message("user", "记住青禾")])

    assert "不要调用任何工具" in message.content
    assert "纯文本" in message.content
    assert "记住青禾" in message.content


def test_extracts_last_complete_summary():
    reply = (
        "<analysis>引用 <summary>草稿</summary></analysis>"
        "<summary>青禾\n最终摘要</summary><summary>未闭合"
    )
    assert extract_summary(reply) == "青禾\n最终摘要"


def test_unclosed_earlier_summary_does_not_pollute_last_complete_block():
    reply = "<summary>旧草稿未闭合\n<summary>青禾\n最终摘要</summary>"

    assert extract_summary(reply) == "青禾\n最终摘要"


def test_summary_tags_in_fenced_code_are_preserved_as_text():
    sections = list(_SECTION_HEADINGS)
    code = "```xml\n<summary>青禾示例</summary>\n```"
    sections[2] += "\n" + code
    summary = "\n".join(sections)

    extracted = extract_summary(f"<summary>\n{summary}\n</summary>")
    assert extracted == summary
    restored = restore_user_section(extracted, ("记住青禾",))
    assert restored is not None
    assert code in restored
    assert "记住青禾" in restored


def test_preserves_a_closing_fence_adjacent_to_the_summary_end_tag():
    summary = "\n".join(_SECTION_HEADINGS) + "\n```text\n青禾\n```"

    assert extract_summary(f"<summary>\n{summary}</summary>") == summary


def test_summary_code_example_with_heading_does_not_count_as_a_section():
    sections = list(_SECTION_HEADINGS)
    code = "```markdown\n## 7 待办任务\n````"
    sections[2] += "\n" + code

    restored = restore_user_section("\n".join(sections), ("记住青禾",))

    assert restored is not None
    assert code in restored
    assert "记住青禾" in restored
