import os
import re
from dataclasses import dataclass
from typing import Any

import regex

_REGEX_LIMIT = 0.05


@dataclass(frozen=True)
class Matcher:
    kind: str
    value: Any = ""
    inner: "Matcher | None" = None
    pattern: regex.Pattern | None = None

    def matches(self, target: Any, *, command: bool = False) -> bool:
        if self.kind == "not":
            assert self.inner is not None
            return not self.inner.matches(target, command=command)
        if self.kind == "exact" and not isinstance(self.value, str):
            return type(target) is type(self.value) and target == self.value
        text = str(target)
        if self.kind == "exact":
            return text == self.value
        if self.kind == "glob":
            return match_pattern(self.value, text, command=command)
        assert self.pattern is not None
        return self.pattern.search(text, timeout=_REGEX_LIMIT) is not None


def compile_matcher(
    kind: str, value: Any = "", *, inner: Matcher | None = None
) -> Matcher:
    if kind == "not" and inner is not None:
        return Matcher(kind, inner=inner)
    if kind == "exact" and type(value) in (str, bool, int, float):
        return Matcher(kind, value)
    if kind == "glob" and isinstance(value, str):
        return Matcher(kind, value)
    if kind == "regex" and isinstance(value, str):
        try:
            return Matcher(kind, value, pattern=regex.compile(value, regex.VERSION0))
        except regex.error as error:
            raise ValueError("正则表达式无效") from error
    raise ValueError("匹配类型或参数无效")


def typed_matcher(pattern: str) -> Matcher:
    operators = len(pattern) - len(pattern.lstrip("!"))
    pattern = pattern[operators:]
    if operators > 32 or (operators and not pattern):
        raise ValueError("反向匹配缺少有效目标")
    if pattern.startswith(("=", "~")):
        match = compile_matcher("exact" if pattern[0] == "=" else "regex", pattern[1:])
    else:
        match = compile_matcher("glob", pattern)
    for _ in range(operators):
        match = compile_matcher("not", inner=match)
    return match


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
