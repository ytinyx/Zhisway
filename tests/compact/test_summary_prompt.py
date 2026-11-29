from zhisway.compact.summary_prompt import extract_summary


def test_extracts_last_complete_summary():
    reply = (
        "<analysis>引用 <summary>草稿</summary></analysis>"
        "<summary>青禾\n最终摘要</summary><summary>未闭合"
    )
    assert extract_summary(reply) == "青禾\n最终摘要"
