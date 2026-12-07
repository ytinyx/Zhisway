from collections.abc import Callable
from copy import deepcopy
from threading import RLock

from .llm import ROLE_TOOL, Message, ToolCall, ToolResult


class Conversation:
    def __init__(
        self,
        *,
        on_append: Callable[[Message], None] | None = None,
        on_replace: Callable[[list[Message]], None] | None = None,
    ) -> None:
        self._messages: list[Message] = []
        self._lock = RLock()
        self._on_append = on_append
        self._on_replace = on_replace

    @classmethod
    def from_messages(
        cls,
        messages: list[Message],
        *,
        on_append: Callable[[Message], None] | None = None,
        on_replace: Callable[[list[Message]], None] | None = None,
    ) -> "Conversation":
        conversation = cls(on_append=on_append, on_replace=on_replace)
        conversation._messages = deepcopy(messages)
        return conversation

    def add_user(self, text: str) -> None:
        self.commit_turn([Message("user", text)])

    def add_assistant(self, text: str) -> None:
        self.commit_turn([Message("assistant", text)])

    def add_assistant_with_tool_calls(self, text: str, calls: list[ToolCall]) -> None:
        self.commit_turn([Message("assistant", text, tool_calls=calls)])

    def add_tool_results(self, results: list[ToolResult]) -> None:
        self.commit_turn([Message(ROLE_TOOL, tool_results=results)])

    def commit_turn(self, messages: list[Message]) -> None:
        with self._lock:
            for message in deepcopy(messages):
                self._messages.append(message)
                if self._on_append is not None:
                    self._on_append(deepcopy(message))

    def replace_messages(self, messages: list[Message] | None) -> None:
        with self._lock:
            self._messages = [] if messages is None else deepcopy(messages)
            if self._on_replace is not None:
                self._on_replace(deepcopy(self._messages))

    def messages(self) -> list[Message]:
        with self._lock:
            return deepcopy(self._messages)

    def length(self) -> int:
        with self._lock:
            return len(self._messages)

    def last_role(self) -> str:
        with self._lock:
            return self._messages[-1].role if self._messages else ""
