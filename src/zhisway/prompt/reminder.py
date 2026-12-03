_PLAN_INTRO = (
    "当前是计划模式。仅用只读工具调研，例如读取文件、路径查找和内容搜索。"
    "给出清晰分步的计划，等待用户"
)
PLAN_MODE_REMINDER = _PLAN_INTRO + "通过 /do 批准执行。"
_SHORT = "继续计划模式，仅用只读工具，列出步骤后等待批准。"
EXECUTE_DIRECTIVE = "请按上面的计划开始执行。"


def system_reminder(body: str) -> str:
    return f"<system-reminder>\n{body}\n</system-reminder>"


def plan_reminder(full: bool, *, approval_hint: str | None = None) -> str:
    if not full:
        return system_reminder(_SHORT)
    body = f"{_PLAN_INTRO}{approval_hint}。" if approval_hint else PLAN_MODE_REMINDER
    return system_reminder(body)


def deferred_tool_reminder(names: list[str]) -> str:
    if not names:
        return ""
    return system_reminder(
        "以下 MCP 工具可按需加载。需要调用时先用 tool_search 查找关键词或用 "
        "select:工具名 加载完整定义。定义从下一次请求开始可用。\n" + "\n".join(names)
    )
