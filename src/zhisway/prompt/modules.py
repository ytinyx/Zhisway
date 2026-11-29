from dataclasses import dataclass


@dataclass(frozen=True)
class Module:
    name: str
    priority: int
    content: str


def fixed_modules() -> list[Module]:
    return [
        Module("身份", 10, "你是 Zhisway，协助用户在终端完成编程任务。"),
        Module(
            "系统约束",
            20,
            "遵循用户授权的工作范围，保护凭据，对可能破坏数据的操作保持谨慎。",
        ),
        Module(
            "任务模式", 30, "分步推进任务，依据工具实际结果决定下一步，完成后总结。"
        ),
        Module(
            "动作执行",
            40,
            "先核对现状再修改。适合并行的只读操作可以合批，有副作用的操作按序请求。",
        ),
        Module(
            "工具使用",
            50,
            "读、找、搜优先用 read_file、glob、grep。编辑前先用 read_file 读取目标，确定唯一替换片段。",
        ),
        Module("语气风格", 60, "直接、简明地描述观察和结论，提示具体错误。"),
        Module(
            "文本输出", 70, "需要时用 Markdown 代码块和列表。完成后给出结果及验证情况。"
        ),
    ]


def optional_modules() -> list[Module]:
    return [
        Module("自定义指令", 80, ""),
        Module("已激活 Skill", 90, ""),
        Module("长期记忆", 100, ""),
    ]
