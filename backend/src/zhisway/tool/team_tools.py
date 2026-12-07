from dataclasses import dataclass

from .registry import Result

STRING = {"type": "string"}
BOOL = {"type": "boolean"}
ARRAY = {"type": "array", "items": STRING}
OBJECT = {"type": "object"}
TASK_FIELDS = {
    "title": STRING,
    "description": STRING,
    "assignee": STRING,
    "required_commits": ARRAY,
}
SPECS = {
    "team_create": ("创建团队。", {"name": STRING, "backend": STRING}, ["name"]),
    "team_delete": ("确认后关闭团队。", {"name": STRING, "force": BOOL}, ["name"]),
    "team_task_create": (
        "创建团队共享任务。",
        {**TASK_FIELDS, "blocked_by": ARRAY},
        ["title"],
    ),
    "team_task_get": ("读取团队任务。", {"task_id": STRING}, ["task_id"]),
    "team_task_list": ("查询团队任务及依赖。", {"status": STRING}, []),
    "team_task_update": (
        "更新、领取任务或申请准备交付。",
        {
            **TASK_FIELDS,
            "task_id": STRING,
            "status": STRING,
            "result": OBJECT,
            "prepare_checkout": STRING,
            **{
                name: ARRAY
                for name in (
                    "add_blocked_by",
                    "remove_blocked_by",
                    "add_blocks",
                    "remove_blocks",
                )
            },
        },
        ["task_id"],
    ),
    "team_send_message": (
        "投递团队文字、计划或关闭报文。",
        {
            "to": STRING,
            "type": {
                "enum": [
                    "text",
                    "plan_request",
                    "plan_approval_response",
                    "shutdown_request",
                    "shutdown_response",
                ]
            },
            "summary": STRING,
            "message": STRING,
            "request_id": STRING,
            "retry_message_id": STRING,
            "approve": BOOL,
            "feedback": STRING,
        },
        ["to"],
    ),
}
NAMES = frozenset(SPECS)
READ = frozenset({"team_task_get", "team_task_list"})


@dataclass(frozen=True)
class TeamTool:
    key: str
    serial = True

    @property
    def category(self) -> str:
        return "read" if self.key in READ else "write"

    @property
    def requires_confirmation(self) -> bool:
        return self.key == "team_delete"

    def name(self) -> str:
        return self.key

    def description(self) -> str:
        return SPECS[self.key][0]

    def parameters(self) -> dict:
        _, fields, required = SPECS[self.key]
        return {
            "type": "object",
            "properties": fields,
            "required": required,
            "additionalProperties": False,
        }

    async def execute(self, args: str) -> Result:
        return Result("团队操作需要可信会话身份。", is_error=True)
