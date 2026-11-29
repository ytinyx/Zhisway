from copy import deepcopy

from .llm import ROLE_TOOL, Message, ToolCall, ToolResult


class Conversation:
    def __init__(self) -> None:
        self._messages: list[Message] = []

    def add_user(self, text: str) -> None:
        self._messages.append(Message(role="user", content=text))

    def add_assistant(self, text: str) -> None:
        self._messages.append(Message(role="assistant", content=text))

    def add_assistant_with_tool_calls(self, text: str, calls: list[ToolCall]) -> None:
        self._messages.append(Message("assistant", text, tool_calls=deepcopy(calls)))

    def add_tool_results(self, results: list[ToolResult]) -> None:
        self._messages.append(Message(ROLE_TOOL, tool_results=deepcopy(results)))

    def commit_turn(self, messages: list[Message]) -> None:
        self._messages.extend(deepcopy(messages))

    def messages(self) -> list[Message]:
        return deepcopy(self._messages)

    def last_role(self) -> str:
        return self._messages[-1].role if self._messages else ""
