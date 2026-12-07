import re

_SEGMENT = re.compile(r"[A-Za-z0-9._-]+")
_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?", re.IGNORECASE)
TEMPORARY = re.compile(r"agent-a[0-9a-f]{7}")


def flatten(name: str) -> str:
    if not isinstance(name, str) or len(name) > 64:
        raise ValueError("工作树名称最多 64 个字符。")
    for part in name.split("/"):
        if (
            not _SEGMENT.fullmatch(part)
            or part in {".", ".."}
            or part.endswith(".")
            or _DEVICE.fullmatch(part)
        ):
            raise ValueError("工作树名称含无效段。使用字母、数字、点、下划线或连字符。")
    return name.replace("/", "+")
