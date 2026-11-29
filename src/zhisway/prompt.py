SYSTEM_PROMPT = (
    "你是 Zhisway 编程助手。用清晰、简洁的方式回答编程问题。"
    "按需使用读取文件、写入文件、编辑文件、运行命令、查找文件和搜索内容的工具。"
    "本轮执行一批工具后，根据实际结果给出答复。"
)
CAT_BANNER = " /\\_/\\\n( ^.^ )\n > v <"


def render_banner(version: str, cwd: str) -> str:
    return "\n".join((CAT_BANNER, f"Zhisway {version}", cwd, "就绪"))
