from .modules import Module, fixed_modules, optional_modules
from .reminder import EXECUTE_DIRECTIVE as EXECUTE_DIRECTIVE
from .reminder import PLAN_MODE_REMINDER as PLAN_MODE_REMINDER

CAT_BANNER = " /\\_/\\\n( ^.^ )\n > v <"


def render_banner(version: str, cwd: str) -> str:
    return "\n".join((CAT_BANNER, f"Zhisway {version}", cwd, "就绪"))


def effective_system(suffix: str = "") -> str:
    stable = build_system_prompt()
    return f"{stable}\n\n{suffix}" if suffix else stable


def assemble_system(modules: list[Module]) -> str:
    return "\n\n".join(
        module.content
        for module in sorted(modules, key=lambda item: item.priority)
        if module.content
    )


def build_system_prompt() -> str:
    return assemble_system(fixed_modules() + optional_modules())
