import logging
from dataclasses import dataclass

from .command import CommandError, CommandUsage, Kind
from .registry import CommandRegistry
from .ui import UI

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ParsedCommand:
    name: str
    args: str


def parse_command(text: str) -> ParsedCommand | None:
    text = text.strip()
    if not text.startswith("/"):
        return None
    body = text[1:]
    if not body or body[0].isspace() or body.startswith("/"):
        return ParsedCommand("", body.strip())
    parts = body.split(maxsplit=1)
    return ParsedCommand(parts[0].casefold(), parts[1] if len(parts) == 2 else "")


async def dispatch(registry: CommandRegistry, ui: UI, text: str) -> bool:
    parsed = parse_command(text)
    if parsed is None:
        return False
    name = parsed.name or ("help" if not parsed.args else "")
    command = registry.lookup(name)
    if command is None:
        ui.output("未知命令。输入 /help 查看可用命令。")
        return True
    try:
        if not ui.idle and command.action_kind(parsed.args) is not Kind.LOCAL:
            ui.output("当前操作进行中，请等待任务完成。")
            return True
        await command.handler(ui, parsed.args)
    except CommandUsage:
        ui.output(f"用法 {command.usage or '/' + command.name}")
    except CommandError as error:
        ui.output(str(error))
    except Exception as error:  # noqa: BLE001
        logger.warning("命令 /%s 处理失败（%s）", command.name, type(error).__name__)
        ui.output(f"/{command.name} 执行失败，请检查当前状态后重试。")
    return True
