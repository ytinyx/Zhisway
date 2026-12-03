from pathlib import Path

from ..mcp.tool import registered_server
from ..tool import Registry, new_default_registry
from ..tool.skill_script import SkillScript
from .definition import Role

CONTROL_TOOLS = frozenset(
    {"agent", "task_list", "task_get", "task_stop", "send_message"}
)
BACKGROUND_TOOLS = frozenset(
    {
        "read_file",
        "write_file",
        "edit_file",
        "glob",
        "grep",
        "bash",
        "load_skill",
        "install_skill",
    }
)


def scoped_registry(
    parent: Registry,
    root: Path,
    role: Role,
    *,
    background: bool,
    readonly: bool = False,
    fork: bool = False,
) -> Registry:
    names = parent.names() - role.excluded - CONTROL_TOOLS
    if role.tools:
        names &= role.tools
    if background:
        names = frozenset(
            name
            for name in names
            if name in BACKGROUND_TOOLS
            or (
                parent.is_deferred(name) and registered_server(parent, name) is not None
            )
            or isinstance(parent.get(name), SkillScript)
        )
    if readonly:
        names = frozenset(name for name in names if parent.is_read_only(name))
    if fork and parent.get("agent") is not None:
        names |= {"agent"}
    return parent.scoped(
        names,
        inherit_active=fork,
        keep_load_skill=False,
        keep_tool_search="tool_search" not in role.excluded,
        local_files=new_default_registry(root),
    )
