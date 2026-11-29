import os
import re
from dataclasses import dataclass, field

from . import Decision

_RULE = re.compile(r"([A-Za-z][A-Za-z_0-9]*)(?:\((.*)\))?", re.DOTALL)
_MCP_RULE = re.compile(r"mcp__[A-Za-z0-9_-]+__(?:[A-Za-z0-9_-]+|\*)")
_SHELL_OPERATORS = re.compile(r"[\r\n;&|<>\x60$]")


@dataclass(frozen=True)
class Rule:
    tool: str
    pattern: str
    allow: bool


def parse_rule(value: str, allow: bool) -> Rule | None:
    value = value.strip()
    if _MCP_RULE.fullmatch(value):
        return Rule(value, "", allow)
    match = _RULE.fullmatch(value)
    if match is None:
        return None
    return Rule(match[1], match[2] or "", allow)


def match_pattern(pattern: str, target: str, *, command: bool = False) -> bool:
    if not pattern:
        return True
    if not command and os.name == "nt":
        pattern, target = pattern.casefold(), target.casefold()
    chunks = []
    index = 0
    while index < len(pattern):
        symbol = pattern[index]
        if symbol == "\\" and index + 1 < len(pattern):
            index += 1
            chunks.append(re.escape(pattern[index]))
        elif symbol == "*":
            recursive = pattern[index : index + 2] == "**"
            if recursive:
                index += 1
            if not command and recursive and pattern[index + 1 : index + 2] == "/":
                chunks.append("(?:.*/)?")
                index += 1
            else:
                chunks.append(".*" if command or recursive else "[^/]*")
        else:
            chunks.append(re.escape(symbol))
        index += 1
    return re.fullmatch("".join(chunks), target, re.DOTALL) is not None


def exact_pattern(value: str) -> str:
    return value.replace("\\", "\\\\").replace("*", "\\*")


@dataclass
class RuleSet:
    allow: list[Rule] = field(default_factory=list)
    deny: list[Rule] = field(default_factory=list)

    def match(self, friendly: str, target: str) -> Decision | None:
        command = friendly == "Bash"
        groups = ((self.deny, Decision.DENY), (self.allow, Decision.ALLOW))
        for rules, decision in groups:
            for rule in rules:
                if friendly.startswith("mcp__"):
                    if rule.tool.endswith("__*") and friendly.startswith(
                        rule.tool[:-1]
                    ):
                        return decision
                    if rule.tool == friendly:
                        return decision
                    continue
                if rule.tool.casefold() != friendly.casefold():
                    continue
                if (
                    command
                    and decision is Decision.ALLOW
                    and _SHELL_OPERATORS.search(target)
                    and rule.pattern != exact_pattern(target)
                ):
                    continue
                if match_pattern(rule.pattern, target, command=command):
                    return decision
        return None
