from copy import deepcopy
from threading import RLock

from .llm import ROLE_TOOL, Message, ToolCall, ToolResult


class Conversation:
    def __init__(self) -> None:
        self._messages: list[Message] = []
        self._lock = RLock()

    def add_user(self, text: str) -> None:
        with self._lock:
            self._messages.append(Message(role="user", content=text))

    def add_assistant(self, text: str) -> None:
        with self._lock:
            self._messages.append(Message(role="assistant", content=text))

    def add_assistant_with_tool_calls(self, text: str, calls: list[ToolCall]) -> None:
        with self._lock:
            self._messages.append(
                Message("assistant", text, tool_calls=deepcopy(calls))
            )

    def add_tool_results(self, results: list[ToolResult]) -> None:
        with self._lock:
            self._messages.append(Message(ROLE_TOOL, tool_results=deepcopy(results)))

    def commit_turn(self, messages: list[Message]) -> None:
        with self._lock:
            self._messages.extend(deepcopy(messages))

    def replace_messages(self, messages: list[Message] | None) -> None:
        with self._lock:
            self._messages = [] if messages is None else deepcopy(messages)

    def messages(self) -> list[Message]:
        with self._lock:
            return deepcopy(self._messages)

    def length(self) -> int:
        with self._lock:
            return len(self._messages)

    def last_role(self) -> str:
        with self._lock:
            return self._messages[-1].role if self._messages else ""
