from dataclasses import dataclass

from ..permission.matcher import Matcher, compile_matcher
from .events import get_field, selectable


@dataclass(frozen=True)
class Condition:
    leaves: tuple[tuple[str, Matcher], ...] = ()
    any_of: bool = False

    def matches(self, payload: dict) -> bool:
        values = (match.matches(get_field(payload, key)) for key, match in self.leaves)
        return any(values) if self.any_of else all(values)


def _leaf(raw: object, depth: int = 0) -> Matcher:
    if not isinstance(raw, dict) or depth >= 16:
        raise ValueError("匹配条件无效或嵌套过深")
    if raw.get("type") == "not" and set(raw) == {"type", "inner"}:
        return compile_matcher("not", inner=_leaf(raw["inner"], depth + 1))
    kind = raw.get("type")
    if not isinstance(kind, str) or set(raw) != {"type", "value"}:
        raise ValueError("匹配项需要 type 和 value")
    return compile_matcher(kind, raw["value"])


def parse_condition(raw: object) -> Condition:
    if not isinstance(raw, dict) or len(raw) != 1:
        raise ValueError("条件须在 all_of 和 any_of 中任选一项")
    key, rows = next(iter(raw.items()))
    if (
        key not in ("all_of", "any_of")
        or not isinstance(rows, list)
        or not 1 <= len(rows) <= 64
    ):
        raise ValueError("条件需要至少一个叶子")
    leaves = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {"field", "match"}
            or not isinstance(row["field"], str)
            or not selectable(row["field"])
        ):
            raise ValueError("条件字段或匹配项无效")
        leaves.append((row["field"], _leaf(row["match"])))
    return Condition(tuple(leaves), key == "any_of")
