PLAN_MODE_REMINDER = (
    "当前是计划模式。仅用只读工具调研，例如读取文件、路径查找和内容搜索。"
    "给出清晰分步的计划，等待用户通过 /do 批准执行。"
)
_SHORT = "继续计划模式，仅用只读工具，列出步骤后等待批准。"
EXECUTE_DIRECTIVE = "请按上面的计划开始执行。"


def system_reminder(body: str) -> str:
    return f"<system-reminder>\n{body}\n</system-reminder>"


def plan_reminder(full: bool) -> str:
    return system_reminder(PLAN_MODE_REMINDER if full else _SHORT)


def deferred_tool_reminder(names: list[str]) -> str:
    if not names:
        return ""
    return system_reminder(
        "以下 MCP 工具可按需加载。需要调用时先用 tool_search 查找关键词或用 "
        "select:工具名 加载完整定义。定义从下一次请求开始可用。\n" + "\n".join(names)
    )
