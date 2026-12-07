"""Private replay data associated with an assistant message and its route."""

import hashlib
import json
from dataclasses import dataclass, field

import httpx

from ..config import ReasoningFormat


def reasoning_source(format: ReasoningFormat, endpoint: str, model: str) -> str:
    identity = [format, str(httpx.URL(endpoint)).rstrip("/"), model]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ThinkingBlock:
    position: int
    value: str = field(repr=False)
    # A missing signature identifies a redacted_thinking block, whose value is data.
    signature: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ReasoningReplay:
    source: str
    text: str | None = field(default=None, repr=False)
    blocks: tuple[ThinkingBlock, ...] = field(default=(), repr=False)
    # The ordinary Anthropic blocks in wire order. Integers are text lengths, None a tool call.
    layout: tuple[int | None, ...] = ()

    def content_values(self) -> tuple[str, ...]:
        if self.text is not None:
            return (self.text,)
        return tuple(
            value
            for block in self.blocks
            for value in (block.value, block.signature)
            if value is not None
        )
