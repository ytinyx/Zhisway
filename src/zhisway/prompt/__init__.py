from .modules import Module, fixed_modules, optional_modules
from .reminder import EXECUTE_DIRECTIVE as EXECUTE_DIRECTIVE

CAT_BANNER = " /\\_/\\\n( ^.^ )\n > v <"


def render_banner(version: str, cwd: str) -> str:
    return "\n".join((CAT_BANNER, f"Zhisway {version}", cwd, "就绪"))


def assemble_system(modules: list[Module]) -> str:
    return "\n\n".join(
        module.content
        for module in sorted(modules, key=lambda item: item.priority)
        if module.content
    )


def build_system_prompt() -> str:
    return assemble_system(fixed_modules() + optional_modules())
