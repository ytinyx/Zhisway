from .registry import Result


class LoadSkillTool:
    category = "read"
    serial = True

    def name(self) -> str:
        return "load_skill"

    def description(self) -> str:
        return "按技能名称装入当前任务所需的指令。"

    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {"name": {"type": "string", "minLength": 1}},
            "required": ["name"],
        }

    async def execute(self, args: str) -> Result:
        return Result("技能激活需要由当前回合处理。", is_error=True)
