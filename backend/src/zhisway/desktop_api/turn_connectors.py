import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack, aclosing

from ..agent.event import Event
from ..application.session import SharedSession
from ..application.workspace import Workspace
from ..command import parse_command
from ..config import ProviderConfig
from ..llm import Provider, ToolCall, new_provider
from ..mcp.config import Config
from ..mcp.manager import Manager
from ..mcp.search import ToolSearch
from ..permission import Mode
from ..skills.executor import ForkProfiles
from ..subagent.definition import Role
from ..subagent.scope import scoped_registry
from ..tool.agent_tool import AgentTool
from ..worktree.manager import Manager as WorktreeManager
from ..worktree.models import WorktreeError
from .runs import Run
from .skill_settings import build_skill_service
from .subagents import load_subagent_catalog
from .team_host import DesktopTeamScope, TeamHost


async def _discover(manager: Manager, cancel: asyncio.Event) -> None:
    connecting = asyncio.create_task(manager.__aenter__())
    stopping = asyncio.create_task(cancel.wait())
    try:
        done, _ = await asyncio.wait(
            (connecting, stopping), return_when=asyncio.FIRST_COMPLETED
        )
        if connecting in done:
            await connecting
    finally:
        stopping.cancel()
        if not connecting.done():
            connecting.cancel()
        await asyncio.gather(connecting, stopping, return_exceptions=True)


async def run_with_connectors(
    session: SharedSession,
    providers: Sequence[ProviderConfig],
    run: Run,
    provider: Provider,
    text: str,
    notes: tuple[tuple[int, str], ...],
    *,
    disabled_tools: frozenset[str],
    mcp: Config,
    compact_provider: Provider | None = None,
    observe_write,
    note_untracked: Callable[[], None],
    subagent_type: str | None = None,
    fork_context: bool = False,
    side_role: Role | None = None,
    workspace: Workspace | None = None,
    team: TeamHost | None = None,
    create_team: Callable[[str], Awaitable[TeamHost]] | None = None,
    acquire_worktrees: Callable[[], Awaitable[WorktreeManager]] | None = None,
) -> AsyncIterator[Event]:
    context = session.runtime.session
    registry = session.registry.scoped(session.registry.names() - disabled_tools)
    async with AsyncExitStack() as resources:
        if mcp.servers and not run.cancel.is_set():
            if any(server.type == "stdio" for server in mcp.servers.values()):
                note_untracked()
            manager = Manager(mcp, context.work_dir)
            resources.push_async_callback(manager.aclose)
            await _discover(manager, run.cancel)
            if not run.cancel.is_set():
                for tool in manager.tools():
                    registry.register(tool, deferred=True)
                if registry.pending_names():
                    registry.register(ToolSearch(registry))
                unavailable = [
                    row.name for row in manager.status() if row.state != "已连接"
                ]
                if unavailable:
                    yield Event(notice="MCP 未能连接：" + "、".join(unavailable))
        if run.cancel.is_set():
            yield Event(done=True, outcome="cancelled")
            return

        if run.main_session_id is None:
            registry.register(AgentTool(foreground_only=True))
        skills = await asyncio.to_thread(build_skill_service, context.operation_root, registry)
        catalog = None
        if run.main_session_id is None:
            catalog = await asyncio.to_thread(load_subagent_catalog, context.work_dir, providers)
        if side_role is not None:
            registry = scoped_registry(
                registry, context.operation_root, side_role,
                background=False, readonly=run.mode is Mode.PLAN,
            )
        team_scope = None
        if (
            team is not None
            and team.manager.team is not None
            and team.manager.team.status == "active"
        ):
            team_scope = team.team_scope(session.runtime)
        elif create_team is not None:
            team_scope = DesktopTeamScope(session.runtime, create_team=create_team)
        worktrees = None
        if run.mode is not Mode.PLAN:
            worktrees = session.manager

        async def open_worktrees() -> WorktreeManager | None:
            nonlocal worktrees
            if run.mode is Mode.PLAN:
                raise WorktreeError("计划模式下不能为子智能体创建隔离工作树。")
            if team_scope is not None and team_scope.manager is not None:
                return team_scope.manager.worktrees
            if worktrees is None and acquire_worktrees is not None:
                return await acquire_worktrees()
            if worktrees is None and workspace is not None:
                try:
                    worktrees = await workspace.manager()
                except OSError:
                    raise WorktreeError("无法访问工作树登记。") from None
                resources.push_async_callback(worktrees.close)
            return worktrees

        profiles = ForkProfiles(
            providers,
            providers[run.model],
            lambda config: new_provider(config, call_log=session.call_log),
        )
        initial_subagent = None
        skill = None
        skill_args = None
        if subagent_type is not None:
            args: dict[str, str | bool] = {
                "description": text.strip()[:96],
                "prompt": text,
                "subagent_type": subagent_type,
            }
            if fork_context:
                args["fork_context"] = True
            initial_subagent = ToolCall(
                "desktop_" + run.id,
                "agent",
                json.dumps(args, ensure_ascii=False),
            )
        elif (
            run.origin == "user" and text.startswith("/")
            and (side_role is None or registry.get("load_skill") is not None)
        ):
            command = parse_command(text)
            if command is not None and (skill := skills.catalog.find(command.name)):
                skill_args = command.args
        events = session.agent(
            provider,
            compact_provider=compact_provider,
            registry=registry,
            skills=skills,
            fork_profiles=profiles,
            catalog=catalog,
            worktrees=worktrees,
            open_worktrees=open_worktrees,
            team=team_scope,
            role=side_role,
            observe_write=observe_write,
            note_untracked=note_untracked,
        ).run(
            session.conversation,
            text,
            run.mode,
            run.cancel,
            origin=run.origin,
            skill=skill,
            skill_args=skill_args,
            submission_notes=notes,
            turn_id=run.id,
            initial_subagent=initial_subagent,
            include_public_reasoning=True,
            include_model_timing=compact_provider is not None,
        )
        async with aclosing(events):
            async for event in events:
                yield event
