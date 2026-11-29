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
