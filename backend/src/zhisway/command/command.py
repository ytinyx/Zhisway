from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum

from .ui import UI


class Kind(StrEnum):
    LOCAL = "local"
    UI = "ui"
    PROMPT = "prompt"


class CommandError(ValueError):
    """An error that can be shown directly in the terminal."""


class CommandUsage(CommandError):
    """The arguments did not match this command's usage."""


@dataclass(frozen=True, slots=True)
class Command:
    name: str
    description: str
    kind: Kind | Callable[[str], Kind]
    handler: Callable[[UI, str], Awaitable[None]]
    aliases: tuple[str, ...] = ()
    hidden: bool = False
    usage: str = ""
    example: str = ""

    def action_kind(self, args: str) -> Kind:
        return self.kind if isinstance(self.kind, Kind) else self.kind(args)
