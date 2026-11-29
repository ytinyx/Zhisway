SYSTEM_PROMPT = "你是 Zhisway 编程助手。用清晰、简洁的方式回答编程问题。"
CAT_BANNER = " /\\_/\\\n( ^.^ )\n > v <"


def render_banner(version: str, cwd: str) -> str:
    return "\n".join((CAT_BANNER, f"Zhisway {version}", cwd, "就绪"))
