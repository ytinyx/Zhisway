"""Recognize common high-risk shell actions before configured rules."""

import re

_BLACKLIST = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\brm\s+(?=[^\r\n;&|]*-[a-z]*r)[^\r\n;&|]*\s+(?:--\s+)?['\"]?(?:/\*?|~|\$HOME|\$\{HOME\})['\"]?(?=\s|$|[;&|])",
        r"\bdd\s+[^\r\n]*\bof\s*=\s*['\"]?/dev/",
        r"\bmkfs(?:\.|\s)",
        r">\s*['\"]?/dev/(?:sd|hd|nvme|disk)",
        r"\bchmod\s+-R\s+0?777\s+/(?:\s|$)",
        r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&",
        r"(?:^|[\s;&|])format(?:\.com|\.exe)?\s+[a-z]:",
        r"\b(?:rd|rmdir|del)\s+(?=[^;&|\r\n]*/s\b)[^;&|\r\n]*\s+[a-z]:\\(?:\*|$)",
    )
)


def hits_blacklist(command: str) -> bool:
    return any(pattern.search(command) for pattern in _BLACKLIST)
