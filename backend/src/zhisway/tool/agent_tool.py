from dataclasses import dataclass

from .registry import Registry, Result
from .task_tools import register_task_tools


class AgentTool:
    category = "read"
    serial = True

    def __init__(self, *, teams: bool = False, foreground_only: bool = False) -> None:
        self.teams = teams
        self.foreground_only = foreground_only

    def name(self) -> str:
        return "agent"

    def description(self) -> str:
        if self.foreground_only:
            if self.teams:
                return "将任务交给指定角色。提供 team_name 和 name 时派为团队队员，其余调用等待前台结果。"
            return "将独立任务交给指定角色，并等待子 Agent 回传结果。"
        return (
            "将独立任务委派给子 Agent。指定 subagent_type 使用具名角色，"
            "省略时从当前对话 Fork 到后台。"
        )

    def parameters(self) -> dict:
        properties = {
            "prompt": {"type": "string", "minLength": 1},
            "description": {"type": "string", "minLength": 1},
            "subagent_type": {"type": "string"},
            "model": {"type": "string"},
        }
        required = ["prompt", "description"]
        if self.foreground_only:
            properties["subagent_type"]["minLength"] = 1
            properties["fork_context"] = {
                "type": "boolean",
                "description": "普通子任务可选。用户要求携带历史时，复制当前主对话的消息快照。",
            }
            required.append("subagent_type")
        else:
            properties.update(
                run_in_background={"type": "boolean"},
                name={"type": "string", "maxLength": 64},
            )
        if self.teams:
            properties.update(
                team_name={"type": "string"},
                name={"type": "string", "maxLength": 64},
                plan_mode_required={"type": "boolean"},
            )
        return {
            "type": "object",
            "properties": properties,
            "required": required,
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
