from dataclasses import dataclass, field
from pathlib import Path

from .conditions import Condition
from .events import Event


@dataclass(frozen=True)
class Action:
    kind: str
    command: str = field(default="", repr=False)
    text: str = field(default="", repr=False)
    url: str = field(default="", repr=False)
    method: str = "POST"
    headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    body: str | None = field(default=None, repr=False)
    include_fields: tuple[str, ...] = ()
    agent_name: str = ""


@dataclass(frozen=True)
class HookRule:
    name: str
    event: Event
    action: Action
    condition: Condition
    project: bool
    once: bool = False
    background: bool = False
    timeout: float = 30


@dataclass(frozen=True)
class HookConfig:
    root: Path
    project_path: Path
    fingerprint: str | None
    sources: tuple[Path, ...] = ()
    rules: tuple[HookRule, ...] = ()
