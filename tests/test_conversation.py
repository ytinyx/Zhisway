def test_history_has_ordered_roles_and_original_markdown() -> None:
    from zhisway.conversation import Conversation

    conversation = Conversation()
    reply = '```python\nprint("青禾")\n```'
    conversation.add_user("用 Python 打印青禾。")
    conversation.add_assistant(reply)

    assert [(message.role, message.content) for message in conversation.messages()] == [
        ("user", "用 Python 打印青禾。"),
        ("assistant", reply),
    ]


def test_messages_returns_new_list_and_new_session_is_empty() -> None:
    from zhisway.conversation import Conversation

    conversation = Conversation()
    conversation.add_user("青禾")
    conversation.add_assistant("收到")

    conversation.messages().clear()

    assert len(conversation.messages()) == 2
    assert Conversation().messages() == []


def test_replacing_history_with_none_clears_it():
    from zhisway.conversation import Conversation

    conversation = Conversation()
    conversation.add_user("青禾")

    conversation.replace_messages(None)

    assert conversation.messages() == []
    assert conversation.length() == 0
    conversation.add_user("新的问题")
    assert conversation.messages()[0].content == "新的问题"


def test_tool_history_commits_and_copies_nested_messages():
    from zhisway.conversation import Conversation
    from zhisway.llm import ToolCall, ToolResult

    staging = Conversation()
    staging.add_user("读代号")
    staging.add_assistant_with_tool_calls(
        "我先读取",
        [
            ToolCall("use_read", "read_file", '{"path":"qinghe.txt"}'),
            ToolCall("use_missing", "read_file", '{"path":"missing.txt"}'),
        ],
    )
    staging.add_tool_results(
        [
            ToolResult("use_read", "青禾"),
            ToolResult("use_missing", "未找到", True),
        ]
    )
    staging.add_assistant("**青禾**")
    conv = Conversation()
    snapshot = staging.messages()
    conv.commit_turn(snapshot)
    snapshot[1].tool_calls.clear()
    snapshot[2].tool_results[0].content = "changed"
    retrieved = conv.messages()
    retrieved[2].tool_results.clear()
    assert [item.role for item in conv.messages()] == [
        "user",
        "assistant",
        "tool",
        "assistant",
    ]
    assert len(conv.messages()[1].tool_calls) == 2
    assert [result.tool_call_id for result in conv.messages()[2].tool_results] == [
        "use_read",
        "use_missing",
    ]
    assert conv.messages()[2].tool_results[0].content == "青禾"
    assert conv.messages()[-1].content == "**青禾**"


def test_last_role():
    from zhisway.conversation import Conversation
    from zhisway.llm import ToolResult

    conv = Conversation()
    assert conv.last_role() == ""
    conv.add_user("问题")
    assert conv.last_role() == "user"
    conv.add_tool_results([ToolResult("id", "结果")])
    assert conv.last_role() == "tool"
    conv.add_assistant("回答")
    assert conv.last_role() == "assistant"
