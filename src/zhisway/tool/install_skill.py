from .registry import Result


class InstallSkillTool:
    category = "command"
    requires_confirmation = True

    def name(self) -> str:
        return "install_skill"

    def description(self) -> str:
        return "从用户指定的 ZIP、目录索引、Skills.sh 或 GitHub URL 安装技能。下载与覆盖需要确认。"

    def parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "source": {"type": "string", "minLength": 1, "maxLength": 2048}
            },
            "required": ["source"],
            "additionalProperties": False,
        }

    async def execute(self, args: str) -> Result:
        return Result("技能安装需要由当前回合处理。", is_error=True)
