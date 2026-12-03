import sys
from collections.abc import Collection
from importlib.resources import files
from pathlib import Path

from .definition import Role, parse_role

MAX_ROLE_BYTES = 64 * 1024


def read_role_file(path: Path) -> bytes:
    if path.resolve() != path or not path.is_file():
        raise ValueError("角色定义需要是普通文件")
    with path.open("rb") as stream:
        payload = stream.read(MAX_ROLE_BYTES + 1)
    if len(payload) > MAX_ROLE_BYTES:
        raise ValueError("角色定义超过 64 KiB")
    return payload


class Catalog:
    def __init__(self, roles: dict[str, Role]) -> None:
        self._roles = roles

    @classmethod
    def load(
        cls, root: Path, *, home: Path | None = None, model_names: Collection[str] = ()
    ) -> "Catalog":
        available = frozenset(model_names)
        roles: dict[str, Role] = {}
        for source, path in (
            ("project", root.resolve() / ".zhisway/agents"),
            ("user", (home or Path.home()).resolve() / ".zhisway/agents"),
        ):
            try:
                entries = sorted(path.glob("*.md")) if path.resolve() == path else ()
            except (OSError, RuntimeError):
                print(f"{path} · 无法读取角色目录", file=sys.stderr)
                continue
            seen = set()
            for entry in entries:
                try:
                    role, diagnostics = parse_role(
                        read_role_file(entry), source, available, entry
                    )
                except (OSError, RuntimeError, ValueError, RecursionError) as error:
                    print(f"{entry} · 跳过角色定义 · {error}", file=sys.stderr)
                    continue
                for detail in diagnostics:
                    print(f"{entry} · {detail}", file=sys.stderr)
                if role.name in seen:
                    print(f"{entry} · 跳过同层重名角色 {role.name}", file=sys.stderr)
                    continue
                seen.add(role.name)
                roles.setdefault(role.name, role)
        resources = files("zhisway.subagent.builtins")
        for name in ("general-purpose", "explore", "plan"):
            role, _ = parse_role(
                resources.joinpath(name + ".md").read_bytes(), "builtin", available
            )
            roles.setdefault(role.name, role)
        return cls(roles)

    def find(self, name: str) -> Role | None:
        return self._roles.get(name.strip().casefold())

    def items(self) -> tuple[Role, ...]:
        return tuple(self._roles[key] for key in sorted(self._roles))

    def describe(self) -> str:
        return "\n".join(f"- {role.name}: {role.description}" for role in self.items())
