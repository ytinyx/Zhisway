import json
from dataclasses import dataclass

from .registry import Registry, Result

TASKS = {
    "task_list": ("列出当前会话的后台任务。", ()),
    "task_get": ("根据任务 ID 查询后台任务状态、用量与结果。", ("task_id",)),
    "task_stop": ("请求取消一个仍在运行的后台任务。", ("task_id",)),
    "send_message": ("给已完成的具名任务派发下一轮。", ("name", "message")),
}


@dataclass(frozen=True, slots=True)
class TaskTool:
    key: str
    serial = True

    @property
    def category(self):
        return "write" if self.key == "send_message" else "read"

    def name(self) -> str:
        return self.key

    def description(self) -> str:
        return TASKS[self.key][0]

    def parameters(self) -> dict:
        fields = TASKS[self.key][1]
        return {
            "type": "object",
            "properties": {
                field: {"type": "string", "minLength": 1} for field in fields
            },
            "required": list(fields),
            "additionalProperties": False,
        }

    async def execute(self, args: str) -> Result:
        return Result("任务操作需要由当前会话处理", is_error=True)


def task_result(data: dict | list) -> Result:
    return Result(json.dumps(data, ensure_ascii=False))


def register_task_tools(registry: Registry) -> None:
    for name in TASKS:
        registry.register(TaskTool(name))
