import re
import shlex
from functools import partial

from ..mcp.prompts import PromptInfo
from .command import Command, CommandError, CommandUsage, Kind
from .ui import UI

_PART = re.compile("[a-z0-9_][a-z0-9_-]{0,63}")


async def _invoke(name: str, ui: UI, args: str) -> None:
    await ui.run("mcp-prompt:" + name, args)


def command_name(info: PromptInfo) -> str:
    server, name = (
        part.casefold().replace("_", "-") for part in (info.server, info.name)
    )
    if not _PART.fullmatch(server) or not _PART.fullmatch(name):
        return ""
    if not all(
        re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,63}", field.name)
        for field in info.arguments
    ):
        return ""
    return f"mcp:{server}:{name}"


def prompt_command(name: str, info: PromptInfo) -> Command:
    args = [
        f"<{arg.name}>" if arg.required else f"[{arg.name}]" for arg in info.arguments
    ]
    if len(args) > 1:
        args = [
            f"{arg.name}=值" if arg.required else f"[{arg.name}=值]"
            for arg in info.arguments
        ]
    return Command(
        name,
        f"{info.description} [mcp]",
        Kind.PROMPT,
        partial(_invoke, name),
        usage=" ".join([f"/{name}", *args]),
    )


def parse_prompt_args(info: PromptInfo, args: str) -> dict[str, str]:
    if len(args.encode("utf-8")) > 16_384:
        raise CommandError("MCP 命令参数超过大小上限")
    names = {arg.name for arg in info.arguments}
    values = {}
    if len(names) == 1 and args:
        (name,) = names
        values[name] = args.removeprefix(name + "=")
    elif args:
        try:
            for entry in shlex.split(args):
                name, separator, value = entry.partition("=")
                if separator != "=" or name not in names or name in values:
                    raise CommandUsage
                values[name] = value
        except ValueError as error:
            if isinstance(error, CommandUsage):
                raise
            raise CommandUsage from error
    if any(arg.required and not values.get(arg.name) for arg in info.arguments):
        raise CommandUsage
    return values
