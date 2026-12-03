from rich.text import Text
from textual.widgets import Static

from ..command import Command, CommandRegistry


class CompletionMenu(Static):
    DEFAULT_CSS = """
    CompletionMenu {
        height: auto;
        max-height: 8;
        padding: 0 1;
        display: none;
    }
    """
    rows = 8

    def __init__(self, registry: CommandRegistry) -> None:
        super().__init__(id="completion", markup=False)
        self._registry = registry
        self._matches: tuple[Command, ...] = ()
        self._current = 0
        self._text: str | None = None
        self._dismissed: str | None = None
        self.moved = False

    def sync(self, text: str) -> None:
        if text == self._text:
            return
        self._text = text
        self._current = 0
        self.moved = False
        if text == self._dismissed:
            return
        self._dismissed = None
        self.display = text.startswith("/") and not any(char.isspace() for char in text)
        self._matches = self._registry.complete(text) if self.display else ()
        if self.display:
            self._redraw()

    def dismiss(self, text: str | None = None) -> None:
        self.display = False
        self._dismissed = text
        self._matches = ()
        self.moved = False

    def move(self, delta: int) -> None:
        if not self._matches:
            return
        self._current = (self._current + delta) % len(self._matches)
        self.moved = True
        self._redraw()

    def selected(self) -> str | None:
        return "/" + self._matches[self._current].name if self._matches else None

    def _redraw(self) -> None:
        if not self._matches:
            self.update(Text("无匹配命令", style="dim"))
            return
        width = max(len(item.name) for item in self._matches)
        start = max(0, self._current - self.rows + 1)
        block = Text()
        for index, item in enumerate(self._matches[start : start + self.rows], start):
            if index != start:
                block.append("\n")
            block.append(
                f"/{item.name:<{width}}  {item.description}",
                style="reverse" if index == self._current else "dim",
            )
        self.update(block)
