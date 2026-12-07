import re
from collections.abc import Iterable

from .command import Command

_KEY = re.compile(r"[a-z0-9_][a-z0-9_:-]*|\?")


class RegistrationError(ValueError):
    """A built-in command definition prevents application startup."""


class CommandRegistry:
    def __init__(self) -> None:
        self._commands: dict[str, Command] = {}
        self._keys: dict[str, Command] = {}
        self._sources: dict[str, frozenset[str]] = {}

    def keys(self, *, excluding: str = "") -> frozenset[str]:
        excluded = self._sources.get(excluding, ())
        return frozenset(
            key for key, command in self._keys.items() if command.name not in excluded
        )

    def replace(self, source: str, commands: Iterable[Command]) -> None:
        previous = self._sources.get(source, ())
        candidate = CommandRegistry()
        for command in self._commands.values():
            if command.name not in previous:
                candidate.register(command)
        names = set()
        for command in commands:
            candidate.register(command)
            names.add(command.name)
        self._commands, self._keys = candidate._commands, candidate._keys
        self._sources[source] = frozenset(names)

    def register(self, command: Command) -> None:
        keys = (command.name, *command.aliases)
        seen: set[str] = set()
        for key in keys:
            if not _KEY.fullmatch(key):
                raise RegistrationError(f"命令名称无效：{key!r}")
            if key in self._keys or key in seen:
                raise RegistrationError(f"命令名称或别名冲突：{key}")
            seen.add(key)
        self._commands[command.name] = command
        self._keys.update(dict.fromkeys(keys, command))

    def lookup(self, name: str) -> Command | None:
        return self._keys.get(name.removeprefix("/").casefold())

    def visible(self) -> tuple[Command, ...]:
        return tuple(
            command
            for name, command in sorted(self._commands.items())
            if not command.hidden
        )

    def complete(self, prefix: str) -> tuple[Command, ...]:
        prefix = prefix.removeprefix("/").casefold()
        return tuple(
            command
            for command in self.visible()
            if any(key.startswith(prefix) for key in (command.name, *command.aliases))
        )
