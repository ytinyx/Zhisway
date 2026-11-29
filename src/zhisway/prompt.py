SYSTEM_PROMPT = (
    "你是 Zhisway 编程助手。用清晰、简洁的方式回答编程问题。"
    "按需使用读取文件、写入文件、编辑文件、运行命令、查找文件和搜索内容的工具。"
    "根据实际结果持续使用工具推进工作，完成后给出简洁答复。"
)
PLAN_MODE_REMINDER = (
    "当前是计划模式。只用读取文件、路径查找和内容搜索调研。"
    "给出清晰分步的计划，等待用户通过 /do 批准执行。"
)
EXECUTE_DIRECTIVE = "请按上面的计划开始执行。"
CAT_BANNER = " /\\_/\\\n( ^.^ )\n > v <"


def render_banner(version: str, cwd: str) -> str:
    return "\n".join((CAT_BANNER, f"Zhisway {version}", cwd, "就绪"))


def effective_system(suffix: str = "") -> str:
    return f"{SYSTEM_PROMPT}\n\n{suffix}" if suffix else SYSTEM_PROMPT
