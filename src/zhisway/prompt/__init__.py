from .modules import Module, fixed_modules, optional_modules
from .reminder import EXECUTE_DIRECTIVE as EXECUTE_DIRECTIVE

CAT_BANNER = " /\\_/\\\n( ^.^ )\n > v <"


def render_banner(version: str, cwd: str) -> str:
    return "\n".join(
        (CAT_BANNER, f"Zhisway {version}", cwd, "就绪 · 输入 /help 查看命令")
    )


def assemble_system(modules: list[Module]) -> str:
    ordered_modules = sorted(modules, key=lambda module: module.priority)
    sections = (module.content.strip() for module in ordered_modules)
    return "\n\n".join(filter(None, sections))


def build_system_prompt(
    instructions: str = "", memory: str = "", skills: str = ""
) -> str:
    return assemble_system(
        fixed_modules() + optional_modules(instructions, memory, skills)
    )
