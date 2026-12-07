"""Stage one foreground turn while durably recording each replayable boundary."""

from uuid import uuid4

from ..conversation import Conversation
from ..llm import Message, Provider, ReasoningReplay
from ..memory import TurnSnapshot
from ..session import Origin, Outcome, Record
from .runtime import SessionRuntime


class Turn:
    def __init__(
        self,
        conversation: Conversation,
        runtime: SessionRuntime | None,
        provider: Provider,
        question: str,
        origin: Origin,
        turn_id: str | None = None,
    ):
        self.staged = Conversation.from_messages(conversation.messages())
        self.conversation = conversation
        self.runtime = runtime
        self.provider = provider
        self.question = question
        self.origin = origin
        self.id = turn_id or uuid4().hex

    async def append(self, message: Message, outcome: Outcome | None = None) -> None:
        self.staged.commit_turn([message])
        runtime = self.runtime
        if runtime is not None and runtime.writer is not None:
            first_user = (
                message.role == "user" and self.real_user and not runtime.has_real_user
            )
            await runtime.archive(
                Record(
                    "message",
                    message=message,
                    turn_id=self.id,
                    origin=self.origin,
                    outcome=outcome,
                    model=self.provider.model if first_user else None,
                )
            )

    @property
    def real_user(self) -> bool:
        return self.origin == "user" and bool(self.question.strip())

    async def finish(
        self,
        text: str,
        outcome: Outcome,
        *,
        reasoning_replay: ReasoningReplay | None = None,
    ) -> None:
        await self.append(
            Message("assistant", text, reasoning_replay=reasoning_replay), outcome
        )
        self.conversation.replace_messages(self.staged.messages())
        if self.runtime is not None and self.real_user:
            self.runtime.has_real_user = True
            if outcome == "success":
                self.runtime.record_success(
                    self.provider, TurnSnapshot(self.id, self.question, text)
                )

    async def rollback(self) -> None:
        if self.runtime is not None:
            await self.runtime.archive(
                Record("rollback", turn_id=self.id, outcome="error")
            )

    async def handoff(self) -> None:
        self.conversation.replace_messages(self.staged.messages())
        if self.runtime is not None:
            await self.runtime.archive(
                Record("turn_end", turn_id=self.id, outcome="handed_off")
            )
            if self.real_user:
                self.runtime.has_real_user = True
