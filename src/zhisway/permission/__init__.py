from enum import IntEnum


class Mode(IntEnum):
    DEFAULT = 0
    NORMAL = DEFAULT
    ACCEPT_EDITS = 1
    PLAN = 2
    BYPASS = 3

    def __str__(self) -> str:
        return ("default", "acceptEdits", "plan", "bypassPermissions")[int(self)]


def parse_mode(value: str) -> tuple[Mode, bool]:
    for mode in Mode:
        if str(mode).casefold() == value.casefold():
            return mode, True
    return Mode.DEFAULT, False


class Decision(IntEnum):
    ALLOW = 0
    DENY = 1
    ASK = 2


class Category(IntEnum):
    READ = 0
    WRITE = 1
    EXEC = 2


class Outcome(IntEnum):
    DENY_ONCE = 0
    ALLOW_ONCE = 1
    ALLOW_FOREVER = 2
