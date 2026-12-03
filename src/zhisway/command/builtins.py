from functools import partial

from .command import Command, CommandError, CommandUsage, Kind
from .registry import CommandRegistry
from .ui import UI

REVIEW_DIRECTIVE = (
    "请审查当前代码变更。先了解实际变更，再指出逻辑缺陷、回归风险、"
    "安全问题和缺少的测试。提供可定位的证据与影响。"
)


async def _help(registry: CommandRegistry, ui: UI, args: str) -> None:
    if args:
        command = registry.lookup(args)
        if command is None:
            raise CommandError("未知命令。输入 /help 查看可用命令。")
        alias = "、".join(f"/{name}" for name in command.aliases)
        lines = [command.description, f"用法 {command.usage or '/' + command.name}"]
        if alias:
            lines.append(f"别名 {alias}")
        if command.example:
            lines.append(f"示例 {command.example}")
        ui.output("\n".join(lines))
        return
    commands = registry.visible()
    width = max(len(command.name) for command in commands)
    ui.output(
        "\n".join(
            f"/{command.name:<{width}}  {command.description}" for command in commands
        )
    )


async def _run(name: str, ui: UI, args: str, *, accepts_args: bool = False) -> None:
    if args and not accepts_args:
        raise CommandUsage
    await ui.run(name, args)


def _plan_kind(args: str) -> Kind:
    return Kind.PROMPT if args else Kind.UI


def _session_kind(args: str) -> Kind:
    parts = args.split(maxsplit=1)
    return (
        Kind.UI
        if parts and parts[0].casefold() in {"delete", "resume", "new"}
        else Kind.LOCAL
    )


def _memory_kind(args: str) -> Kind:
    parts = args.split(maxsplit=1)
    if parts and (
        parts[0].casefold() in {"add", "clear"}
        or parts[0].casefold() == "edit"
        and len(parts) == 2
    ):
        return Kind.UI
    return Kind.LOCAL


def _permission_kind(args: str) -> Kind:
    parts = args.split(maxsplit=1)
    if parts and parts[0].casefold() in {"mode", "add", "reset"}:
        return Kind.UI
    return Kind.LOCAL


def register_builtins(
    registry: CommandRegistry, *, include_review: bool = True
) -> None:
    registry.register(
        Command(
            "help",
            "显示命令帮助",
            Kind.LOCAL,
            partial(_help, registry),
            ("h", "?"),
            usage="/help [命令]",
            example="/help session",
        )
    )
    for name, description, kind, aliases in (
        ("clear", "清空界面并开启新会话", Kind.UI, ()),
        ("compact", "手动压缩上下文", Kind.UI, ("c",)),
        ("do", "按计划开始执行", Kind.PROMPT, ()),
        ("exit", "退出终端会话", Kind.UI, ()),
        ("mcp", "查看 MCP 服务状态", Kind.LOCAL, ()),
        ("resume", "选择历史会话", Kind.UI, ()),
        ("status", "查看模型与会话状态", Kind.LOCAL, ("s",)),
    ):
        registry.register(
            Command(name, description, kind, partial(_run, name), aliases)
        )
    registry.register(
        Command(
            "plan",
            "进入计划模式",
            _plan_kind,
            partial(_run, "plan", accepts_args=True),
            ("p",),
            usage="/plan [任务]",
            example="/plan 检查当前项目的发布流程",
        )
    )
    if include_review:
        _register_review(registry)
    registry.register(
        Command(
            "session",
            "管理会话存档",
            _session_kind,
            partial(_run, "session", accepts_args=True),
            usage="/session [list | resume <ID> | new | delete <ID>]",
            example="/session list",
        )
    )
    _register_management(registry)


def _register_review(registry: CommandRegistry) -> None:
    registry.register(
        Command(
            "review",
            "发起代码审查",
            Kind.PROMPT,
            partial(_run, "review", accepts_args=True),
            usage="/review [关注点]",
            example="/review 重点检查文件版本冲突",
        )
    )


def _register_management(registry: CommandRegistry) -> None:
    registry.register(
        Command(
            "team",
            "管理团队协作",
            lambda args: (
                Kind.LOCAL if args.split()[:1] in (["list"], ["info"]) else Kind.UI
            ),
            partial(_run, "team", accepts_args=True),
            usage="/team list | info <团队> | resume <团队> | kill <成员> | delete <团队> [--force]",
            example="/team info release",
        )
    )
    registry.register(
        Command(
            "worktree",
            "管理 Git 工作树",
            lambda args: Kind.LOCAL if args.strip() == "list" else Kind.UI,
            partial(_run, "worktree", accepts_args=True),
            usage="/worktree [create <名称> | list | enter <名称> | exit [--remove] [--discard] | remove <名称> [--discard]]",
            example="/worktree create release/fix",
        )
    )
    registry.register(
        Command(
            "hooks",
            "查看生命周期钩子或管理项目授权",
            lambda args: Kind.UI if args else Kind.LOCAL,
            partial(_run, "hooks", accepts_args=True),
            usage="/hooks [trust | revoke]",
            example="/hooks",
        )
    )
    registry.register(
        Command(
            "memory",
            "查看或管理长期记忆",
            _memory_kind,
            partial(_run, "memory", accepts_args=True),
            usage="/memory [list [project|user] | edit [笔记ID] | add <类型> <短名> <正文> | clear <project|user|all>]",
            example="/memory list project",
        )
    )
    registry.register(
        Command(
            "permission",
            "查看或管理权限",
            _permission_kind,
            partial(_run, "permission", accepts_args=True),
            usage="/permission [mode <模式> | rules | add <规则> <allow|deny|ask> | reset]",
            example="/permission rules",
        )
    )
    registry.register(
        Command(
            "rewind",
            "按检查点回退文件或对话",
            lambda args: Kind.UI if args else Kind.LOCAL,
            partial(_run, "rewind", accepts_args=True),
            usage="/rewind [检查点 [files|conversation|both] | retry]",
            example="/rewind 40c1a09f632a both",
        )
    )
