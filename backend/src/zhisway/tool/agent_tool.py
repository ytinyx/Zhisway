from dataclasses import dataclass

from .registry import Registry, Result
from .task_tools import register_task_tools


class AgentTool:
    category = "read"
    serial = True

    def __init__(self, *, teams: bool = False) -> None:
        self.teams = teams

    def name(self) -> str:
        return "agent"

    def description(self) -> str:
        return (
            "将独立任务委派给子 Agent。指定 subagent_type 使用具名角色，"
            "省略时从当前对话 Fork 到后台。"
        )

    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "minLength": 1},
                "description": {"type": "string", "minLength": 1},
                "subagent_type": {"type": "string"},
                "model": {"type": "string"},
                "run_in_background": {"type": "boolean"},
                "name": {"type": "string", "maxLength": 64},
                **(
                    {
                        "team_name": {"type": "string"},
                        "plan_mode_required": {"type": "boolean"},
                    }
                    if self.teams
                    else {}
                ),
            },
            "required": ["prompt", "description"],
            "additionalProperties": False,
        }

    async def execute(self, args: str) -> Result:
        return Result("子 Agent 需要由当前会话委派", is_error=True)


@dataclass
class HandoffResult(Result):
    task_id: str = ""


def register_subagent_tools(registry: Registry) -> None:
    registry.register(AgentTool())
    register_task_tools(registry)
