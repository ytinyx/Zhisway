import re
from dataclasses import dataclass, field

from . import Decision
from .matcher import Matcher, match_pattern, typed_matcher

_RULE = re.compile(r"([A-Za-z][A-Za-z_0-9]*)(?:\((.*)\))?", re.DOTALL)
_SKILL_RULE = re.compile(r"skill__[a-z][a-z0-9-]{0,31}__[a-z][a-z0-9_-]{0,22}")
_MCP_RULE = re.compile(
    r"(mcp__[A-Za-z0-9_-]+__(?:[A-Za-z0-9_-]+|\*))(?:\(server=([A-Za-z0-9_-]+)\))?"
)
_SHELL_OPERATORS = re.compile(r"[\r\n;&|<>\x60$]")


@dataclass(frozen=True)
class Rule:
    tool: str
    pattern: str
    allow: bool
    mcp_server: str | None = None
    matcher: Matcher | None = field(default=None, repr=False)


def _ambiguous_mcp_name(name: str) -> bool:
    body = name.removeprefix("mcp__")
    end = len(body) - 1
    first = body.find("__", 1, end)
    # Each boundary must leave a non-empty service and tool, including overlaps.
    return first != -1 and body.find("__", first + 1, end) != -1


def mcp_exact_rule(name: str, server: str) -> str:
    return f"{name}(server={server})" if _ambiguous_mcp_name(name) else name


def parse_rule(value: str, allow: bool, *, typed: bool = False) -> Rule | None:
    value = value.strip()
    if _SKILL_RULE.fullmatch(value):
        return Rule(value, "", allow)
    if value.startswith("mcp__"):
        match = _MCP_RULE.fullmatch(value)
        if match is None:
            return None
        name, server = match.groups()
        wildcard = name.endswith("__*")
        if server is not None:
            if wildcard or not name.startswith(f"mcp__{server}__"):
                return None
        elif allow and not wildcard and _ambiguous_mcp_name(name):
            return None
        return Rule(name, "", allow, server)
    match = _RULE.fullmatch(value)
    if match is None:
        return None
    pattern = match[2] or ""
    matcher = typed_matcher(pattern) if typed else None
    return Rule(match[1], pattern, allow, matcher=matcher)


def exact_pattern(value: str) -> str:
    return value.replace("\\", "\\\\").replace("*", "\\*")


def persistent_pattern(value: str) -> str:
    pattern = exact_pattern(value)
    return "\\" + pattern if value.startswith(("=", "~", "!")) else pattern


@dataclass
class RuleSet:
    allow: list[Rule] = field(default_factory=list)
    deny: list[Rule] = field(default_factory=list)
    ask: list[Rule] = field(default_factory=list)

    def match(
        self, friendly: str, target: str, *, mcp_server: str | None = None
    ) -> Decision | None:
        command = friendly == "Bash"
        groups = (
            (self.deny, Decision.DENY),
            (self.ask, Decision.ASK),
            (self.allow, Decision.ALLOW),
        )
        for rules, decision in groups:
            for rule in rules:
                if friendly.startswith("mcp__"):
                    if (
                        mcp_server is not None
                        and rule.tool in (friendly, f"mcp__{mcp_server}__*")
                        and rule.mcp_server in (None, mcp_server)
                    ):
                        return decision
                    continue
                if rule.tool.casefold() != friendly.casefold():
                    continue
                matcher = rule.matcher
                if (
                    command
                    and decision is Decision.ALLOW
                    and _SHELL_OPERATORS.search(target)
                ):
                    is_exact = (
                        matcher.value == target
                        if matcher is not None and matcher.kind == "exact"
                        else (matcher is None or matcher.kind == "glob")
                        and rule.pattern
                        in (exact_pattern(target), persistent_pattern(target))
                    )
                    if not is_exact:
                        continue
                if (
                    matcher.matches(target, command=command)
                    if matcher is not None
                    else match_pattern(rule.pattern, target, command=command)
                ):
                    return decision
        return None
