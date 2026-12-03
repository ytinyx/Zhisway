from functools import partial

from ..skills import Skill
from .command import Command, Kind
from .ui import UI


async def _management(ui: UI, args: str) -> None:
    await ui.run("skill", args)


def management_command() -> Command:
    return Command(
        "skill",
        "查看和重载技能",
        lambda args: Kind.UI if args.casefold() == "reload" else Kind.LOCAL,
        _management,
        usage="/skill [list | info <名称> | reload]",
        example="/skill info review",
    )


async def _invoke(name: str, ui: UI, args: str) -> None:
    await ui.run("skill:" + name, args)


def dynamic_commands(skills: tuple[Skill, ...]) -> tuple[Command, ...]:
    return tuple(
        Command(
            skill.name,
            f"{skill.description} [skill]",
            Kind.PROMPT,
            partial(_invoke, skill.name),
            usage=f"/{skill.name} [参数]",
        )
        for skill in skills
    )
