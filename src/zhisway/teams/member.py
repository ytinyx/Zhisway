from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import aclosing
from hashlib import sha256
from pathlib import Path

from ..agent import Agent
from ..agent.event import ApprovalRequest
from ..agent.runtime import SessionRuntime
from ..config import ProviderConfig, effective_context_window
from ..conversation import Conversation
from ..hooks.engine import HookEngine
from ..instructions import load_instructions
from ..permission import Mode, Outcome
from ..permission.engine import new_engine
from ..session import Record, SessionWriter, load_session
from ..skills.executor import ForkProfiles, endpoint
from ..subagent.definition import Role
from ..subagent.dispatch import _resolve_model
from ..subagent.runner import effective_mode
from ..subagent.tasks import TaskManager
from ..worktree.manager import git
from ..worktree.setup import LOCAL_SETTINGS
from .context import TeamContext
from .manager import TeamManager
from .models import Member, Team, TeamError


def endpoint_key(config: ProviderConfig) -> str:
    identity = (config.protocol, *endpoint(config))
    return sha256(repr(identity).encode("utf-8")).hexdigest()


async def execute_member(
    manager: TeamManager,
    team: Team,
    member: Member,
    lead: Agent,
    mode: Mode,
    approve: Callable[[ApprovalRequest], None] | None,
) -> str:
    if lead._catalog is None:
        raise TeamError("队员角色目录不可用。")
    role = (
        lead._catalog.find(member.role)
        if member.role != "fork"
        else Role("fork", "团队任务", "", "builtin")
    )
    if role is None or (
        member.role_fingerprint and role.fingerprint != member.role_fingerprint
    ):
        raise TeamError("队员角色定义已变化。")
    await manager._owned_tree(team, member)
    context = manager.context(team, member)
    writer = SessionWriter.open(context, secrets=lead._secrets)
    if writer is None:
        raise TeamError("队员会话已被占用。")
    provider = lead._provider
    owned_provider = False
    request = None
    runtime = None
    try:
        config = _resolve_model(lead, member.model, "inherit")
        if member.endpoint_key:
            profiles = lead._fork_profiles
            if (
                profiles is None
                or endpoint_key(config or profiles.selected) != member.endpoint_key
            ):
                raise TeamError("队员绑定的模型服务已变化，请恢复原配置后续派。")
        if config is not None:
            if lead._fork_profiles is None:
                raise TeamError("队员模型配置已不可用。")
            provider = lead._fork_profiles.open_provider(config)
            owned_provider = True
        loaded = await asyncio.to_thread(load_session, context)
        runtime = SessionRuntime(
            context,
            effective_context_window(config)
            if config
            else lead._runtime.context_window,
            writer=writer,
            instructions=load_instructions(context.operation_root),
            tasks=TaskManager(enabled=False),
        )
        runtime.restore_state(loaded)
        conversation = Conversation.from_messages(loaded.messages)
        if loaded.discard_range:
            await runtime.archive(
                Record(
                    "resume_boundary",
                    messages=tuple(loaded.messages),
                    discard_range=loaded.discard_range,
                )
            )
        root = context.operation_root
        names = lead._base_registry.names() - {
            "task_list",
            "task_stop",
            "task_get",
            "send_message",
        }
        if role.tools:
            names &= role.tools | {"agent"}
        names -= role.excluded
        registry = lead._base_registry.scoped(names, keep_load_skill=False).relocated(
            root
        )
        base = (
            lead._permission_engine or new_engine(Path(team.archive_root))
        ).refreshed()
        local = not await git(root, "ls-files", "--", LOCAL_SETTINGS)
        permission = base.in_checkout(root, local_enabled=local)
        home = lead._hooks.trust.path.parent.parent if lead._hooks else None
        hooks = HookEngine.load(root, home=home, secrets=lead._secrets)
        scope = TeamContext(manager, runtime, member=member, approve=approve)
        profiles = lead._fork_profiles
        if profiles is not None and config is not None:
            profiles = ForkProfiles(profiles.available, config, profiles.open_provider)
        agent = Agent(
            provider,
            registry,
            runtime=runtime,
            secrets=lead._secrets,
            permission_engine=permission,
            hooks=hooks,
            ancestors=(member.name,),
            role=role,
            catalog=lead._catalog,
            worktrees=manager.worktrees,
            team=scope,
            fork_profiles=profiles,
        )
        level = effective_mode(mode, role)
        if member.plan_required and member.plan.get("state") != "approved":
            level = Mode.PLAN
        outcome = None
        async with aclosing(
            agent.run(conversation, "处理本轮团队消息。", level, origin="team")
        ) as stream:
            async for event in stream:
                if event.approval is not None:
                    request = event.approval
                    request.task_id = member.id
                    if approve is None:
                        request.respond.set_result(Outcome.DENY_ONCE)
                    else:
                        approve(request)
                if event.err is not None:
                    raise TeamError(str(event.err))
                if event.done:
                    outcome = event.outcome
        if outcome != "success" or runtime._archive_failed:
            raise TeamError(f"队员本轮未结算成功（{outcome or 'error'}）。")
        return conversation.messages()[-1].content
    finally:
        if request is not None and not request.respond.done():
            request.respond.cancel()
        if runtime is not None:
            await runtime.tasks.close()
        await writer.aclose()
        if owned_provider:
            await provider.aclose()
