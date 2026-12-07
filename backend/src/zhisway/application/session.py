import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from .. import __version__
from ..agent import Agent
from ..agent.runtime import SessionRuntime
from ..compact.state import SessionContext
from ..config import ProviderConfig, effective_context_window
from ..conversation import Conversation
from ..hooks.engine import HookEngine
from ..hooks.events import Event as HookEvent
from ..instructions import load_instructions
from ..llm import Provider, Usage, new_provider
from ..llm.call_log import ModelCallLog
from ..memory import MemoryManager
from ..permission import Mode
from ..permission.engine import Engine
from ..session import Record, SessionInfo, SessionWriter
from ..skills.executor import ForkProfiles
from ..skills.service import SkillService
from ..subagent.catalog import Catalog
from ..subagent.definition import Role
from ..teams.context import TeamContext
from ..tool import Registry
from ..worktree.manager import Manager
from ..worktree.models import Worktree, WorktreeError
from ..worktree.session import Selection
from .hooks import close_session_hooks, dispatch_session_hook
from .resume import prepare_resume
from .workspace import Workspace, workspace_resources, worktree_permission

_DESKTOP_PLAN_APPROVAL = "从权限菜单切换模式，再发送执行指令"


async def archive_usage(
    runtime: SessionRuntime, usage: Usage, incomplete: bool, *, required: bool = True
) -> bool:
    return await runtime.archive(
        Record("usage", usage=usage, usage_incomplete=incomplete), required=required
    )


class BindingUnavailable(WorktreeError):
    """A stored checkout needs an explicit decision before another write."""


@dataclass
class SharedSession:
    runtime: SessionRuntime
    conversation: Conversation
    registry: Registry
    permissions: Engine
    hooks: HookEngine
    providers: list[tuple[ProviderConfig, Provider]]
    call_log: ModelCallLog
    secrets: tuple[str, ...]
    usage_incomplete: bool
    manager: Manager | None = None
    tree: Worktree | None = None
    notices: list[str] = field(default_factory=list)
    mode: Mode = field(default=Mode.DEFAULT, kw_only=True)

    def agent(
        self,
        provider: Provider,
        *,
        compact_provider: Provider | None = None,
        registry: Registry | None = None,
        skills: SkillService | None = None,
        fork_profiles: ForkProfiles | None = None,
        catalog: Catalog | None = None,
        worktrees: Manager | None = None,
        open_worktrees: Callable[[], Awaitable[Manager | None]] | None = None,
        team: TeamContext | None = None,
        role: Role | None = None,
        observe_write=None,
        note_untracked=None,
    ) -> Agent:
        return Agent(
            provider,
            self.registry if registry is None else registry,
            __version__,
            compact_provider=compact_provider,
            runtime=self.runtime,
            secrets=self.secrets,
            permission_engine=self.permissions,
            hooks=self.hooks,
            plan_approval_hint=_DESKTOP_PLAN_APPROVAL,
            skills=skills,
            fork_profiles=fork_profiles,
            catalog=catalog,
            worktrees=worktrees,
            open_worktrees=open_worktrees,
            team=team,
            role=role,
            scope_limit=registry.names() if role is not None and registry is not None else None,
            observe_write=observe_write,
            note_untracked=note_untracked,
        )

    def provider(self, config: ProviderConfig, secrets: tuple[str, ...]) -> Provider:
        self.runtime.context_window = effective_context_window(config)
        if set(secrets) - set(self.secrets):
            self.secrets = tuple(dict.fromkeys((*self.secrets, *secrets)))
            if self.runtime.writer:
                self.runtime.writer.update_secrets(self.secrets)
            self.call_log.update_secrets(self.secrets)
            self.hooks.secrets = self.secrets
            if self.runtime.memory is not None:
                self.runtime.memory = MemoryManager(
                    self.runtime.session.work_dir, secrets=self.secrets
                )
        for known, provider in self.providers:
            if known == config:
                return provider
        provider = new_provider(config, call_log=self.call_log)
        self.providers.append((config, provider))
        return provider

    async def close(self, *, mode: Mode | None = None) -> None:
        try:
            await self.runtime.tasks.close()
            await close_session_hooks(
                self.hooks, self.runtime, self.mode if mode is None else mode
            )
            await self.runtime.scheduler.shutdown()
        finally:
            try:
                await self.runtime.close_writer()
                await asyncio.gather(
                    *(provider.aclose() for _, provider in self.providers)
                )
            finally:
                self.call_log.close()
                if self.manager is not None:
                    if self.tree is not None:
                        await self.manager.release(self.tree.name)
                    await self.manager.close()


async def open_session(
    workspace: Workspace,
    context: SessionContext,
    info: SessionInfo | None,
    model_index: int,
    cancel: asyncio.Event,
    *,
    mode: Mode = Mode.DEFAULT,
    original: bool = False,
    manager: Manager | None = None,
    secrets: tuple[str, ...] = (),
    compact_on_resume: bool = True,
    use_memory: bool = True,
    mutation_lock: asyncio.Lock | None = None,
) -> SharedSession:
    root = workspace.root
    secrets = tuple(
        dict.fromkeys((*secrets, *(item.api_key for item in workspace.providers)))
    )
    config = workspace.providers[model_index]
    permissions, instructions, memory, hooks = workspace_resources(
        root, workspace.providers
    )
    hooks.secrets = secrets
    memory = MemoryManager(root, secrets=secrets) if use_memory else None
    registry = workspace.registry
    call_log = ModelCallLog(root, secrets=secrets)
    provider = new_provider(config, call_log=call_log)
    tree = None
    own_manager = manager is None
    base_context = context
    runtime = None
    try:
        try:
            selection = Selection.load(context) if info and not original else None
            if not original and (selection or (info is None and workspace.binding)):
                manager = manager or await workspace.manager()
                if selection:
                    tree = await selection.acquire(manager, exclusive=own_manager)
                else:
                    selected = workspace.selected_tree(manager)
                    tree = await manager.acquire(
                        selected.name, retain=True, expected_id=selected.id
                    )
                    selection = await Selection.capture(manager, context, tree, root)
                    selection.save(context)
                context = context.in_checkout(tree.path, tree.id)
                permissions = await worktree_permission(permissions, tree.path, root)
                registry = registry.relocated(tree.path)
                hooks = HookEngine.load(tree.path, secrets=secrets)
                instructions = load_instructions(tree.path)
        except (OSError, WorktreeError) as exc:
            if info:
                raise BindingUnavailable(str(exc)) from exc
            raise
        window = effective_context_window(config)
        if info:
            candidate = await prepare_resume(
                root,
                info,
                provider,
                registry,
                context_window=window,
                mode=mode,
                instructions=instructions,
                memory=memory,
                cancel=cancel,
                secrets=secrets,
                context=context,
                plan_approval_hint=_DESKTOP_PLAN_APPROVAL,
                compact_on_resume=compact_on_resume,
                mutation_lock=mutation_lock,
            )
            runtime, conversation = candidate.runtime, candidate.conversation
            notices, incomplete = candidate.notices, candidate.usage_incomplete
            if original:
                Selection.clear(base_context)
        else:
            try:
                writer = SessionWriter.open(context, secrets=secrets)
            except (OSError, RuntimeError, ValueError):
                writer = None
            runtime = SessionRuntime(
                context, window, writer=writer, instructions=instructions, memory=memory
            )
            conversation, notices, incomplete = Conversation(), [], False
        if mutation_lock is not None:
            runtime.mutation_lock = mutation_lock
        runtime.tasks.enabled = False
        await dispatch_session_hook(
            hooks,
            HookEvent.SESSION_RESUME if info else HookEvent.SESSION_START,
            runtime,
            mode,
        )
        return SharedSession(
            runtime,
            conversation,
            registry,
            permissions,
            hooks,
            [(config, provider)],
            call_log,
            secrets,
            incomplete,
            manager if tree else None,
            tree,
            notices,
            mode=mode,
        )
    except BaseException:
        if runtime is not None:
            await runtime.close_writer()
        await provider.aclose()
        call_log.close()
        if manager is not None and tree is not None:
            await manager.release(tree.name)
        if manager is not None and own_manager:
            await manager.close()
        raise
