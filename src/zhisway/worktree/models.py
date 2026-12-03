from dataclasses import asdict, dataclass, field
from pathlib import Path


class WorktreeError(RuntimeError):
    """An unavailable or unsafe worktree operation."""


@dataclass(slots=True)
class Worktree:
    id: str
    name: str
    path: Path
    branch: str
    source: Path
    based_on: str
    base_commit: str
    created: str
    touched: str
    manual: bool
    retained: bool = False
    incomplete: bool = False
    prepared: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    team_owner: str = ""
    removal_tip: str = ""

    def record(self) -> dict:
        return {**asdict(self), "path": str(self.path), "source": str(self.source)}

    @classmethod
    def from_record(cls, data: dict) -> "Worktree":
        return cls(
            **{**data, "path": Path(data["path"]), "source": Path(data["source"])}
        )


@dataclass(frozen=True, slots=True)
class Removal:
    directory_removed: bool
    branch_removed: bool
    reason: str = ""
    settled: bool = True

    @property
    def removed(self) -> bool:
        return self.directory_removed and self.branch_removed and self.settled
