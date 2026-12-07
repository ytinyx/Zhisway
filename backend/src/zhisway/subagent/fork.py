from copy import deepcopy

from ..llm import ROLE_TOOL, Message, ToolResult

FORK_BOILERPLATE = (
    "<fork_boilerplate>\n"
    "完成分配的任务并简明回报范围、结果与待核对项。"
    "本任务在隔离对话中执行，按自己的工具权限操作。\n"
    "</fork_boilerplate>"
)


def fork_messages(messages: list[Message]) -> list[Message]:
    snapshot = deepcopy(messages)
    if not snapshot:
        return snapshot
    index = len(snapshot) - 1
    last = snapshot[index]
    if last.role == ROLE_TOOL and index:
        index -= 1
    calls = snapshot[index].tool_calls
    if not calls:
        return snapshot
    final = snapshot[index + 1] if index + 1 < len(snapshot) else None
    existing = (
        {result.tool_call_id: result for result in final.tool_results} if final else {}
    )
    results = [
        existing.get(call.id)
        or ToolResult(call.id, "父任务调用尚未结束。", is_error=True)
        for call in calls
    ]
    snapshot[index + 1 :] = [Message(ROLE_TOOL, tool_results=results)]
    return snapshot
