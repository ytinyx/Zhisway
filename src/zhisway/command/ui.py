from typing import Protocol


class UI(Protocol):
    @property
    def idle(self) -> bool: ...

    def output(self, text: str) -> None: ...

    async def run(self, name: str, args: str) -> None: ...
