from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import TYPE_CHECKING

from ..agent.event import ApprovalRequest, Event
from ..llm import Message, ToolCall, mask_credentials
from ..permission import Mode, Outcome
from ..skills.executor import endpoint
from ..teams.models import TeamError
from ..tool import Result, parse_arguments
from ..tool.agent_tool import AgentTool, HandoffResult
from ..tool.task_tools import task_result
from ..worktree.models import WorktreeError
from ..worktree.task import worktree_message
from .definition import Role
from .fork import fork_messages
from .runner import ChildRunner, effective_mode
from .tasks import AUTO_BACKGROUND_SECONDS, TaskRun

if TYPE_CHECKING:
    from ..agent.agent import Agent
    from ..config import ProviderConfig


async def dispatch_task_call(
    agent: Agent,
    call: ToolCall,
    messages: list[Message],
    owner: str,
    mode: Mode,
    cancel: asyncio.Event | None,
) -> AsyncGenerator[Event | Result, None]:
    runtime, catalog = agent._runtime, agent._catalog
    assert runtime is not None and catalog is not None
    manager = runtime.tasks
    try:
        args = parse_arguments(call.input)
        if call.name == "task_list":
            yield task_result([task.summary() for task in manager.list()])
            return
        if call.name == "task_get":
            yield task_result(manager.get(args["task_id"]).detail())
            return
        if call.name == "task_stop":
            task = manager.get(args["task_id"])
            requested = manager.stop(task.id)
            yield task_result(
                {
                    "task_id": task.id,
                    "status": "cancellation_requested" if requested else task.status,
                }
            )
            return
        if call.name == "send_message":
            task = manager.resumable(args["name"])
            runner = task.worker
            if not isinstance(runner, ChildRunner):
                raise ValueError("当前任务上下文不可续派")
            mode = effective_mode(mode, runner.role)
            runner.validate_resume(agent, mode)
            if approval := _endpoint_approval(agent, runner.model, task.label):
                yield Event(approval=approval)
                if not await _approved(approval, cancel):
                    raise ValueError("本次续派未获准使用该模型服务")
            try:
                await runner.workspace.prepare()
                if cancel is not None and cancel.is_set():
                    raise ValueError("已取消续派")
                manager.resume(task, args["message"], owner=owner)
            except BaseException:
                await runner.workspace.abort()
                raise
            runner.parent = agent
            runner.mode = mode
            task.readonly = mode is Mode.PLAN
            yield task_result({"task_id": task.id, "status": "async_launched"})
            return

        fork_context = args.get("fork_context", False)
        if type(fork_context) is not bool:
            raise ValueError("fork_context 需要布尔值")
        if fork_context and (
            not isinstance(tool := agent._registry.get("agent"), AgentTool)
            or not tool.foreground_only
            or args.get("team_name")
        ):
            raise ValueError("fork_context 适用于普通桌面子任务")

        if team_name := args.get("team_name"):
            scope = agent._team
            team = scope.team() if scope is not None else None
            if (
                scope is None
                or scope.member is not None
                or team is None
                or team.slug != team_name
            ):
                raise TeamError("只能向当前 Lead 已创建的团队派员。")
            if not scope.can_start_member() or mode is Mode.PLAN:
                raise TeamError("当前模式不允许启动团队队员。")
            assert scope.manager is not None
            controller = scope.delegation_agent(agent)
            roles = controller._catalog or catalog
            name = args.get("subagent_type")
            use_fork = not name and scope.fork
            role = (
                Role("fork", "团队任务", "", "builtin")
                if use_fork
                else roles.find(name or "general-purpose")
            )
            if role is None:
                raise TeamError("找不到队员角色。")
            model = _resolve_model(controller, args.get("model"), role.model)
            profiles = controller._fork_profiles
            selected = model or profiles.selected if profiles is not None else model
            if approval := _endpoint_approval(
                agent, selected, args["description"], include_snapshot=use_fork
            ):
                yield Event(approval=approval)
                if not await _approved(approval, cancel):
                    raise TeamError("未获准使用该模型服务。")
            if cancel is not None and cancel.is_set():
                raise TeamError("已取消派员。")
            from ..teams.member import endpoint_key

            member = await scope.manager.add(
                team,
                args.get("name") or role.name,
                role.name,
                source=runtime.session.operation_root,
                plan_required=args.get("plan_mode_required", False)
                or role.plan_mode_required,
                fingerprint=role.fingerprint,
                model=model.name if model else "inherit",
                endpoint_key=endpoint_key(selected) if selected else "",
                messages=tuple(fork_messages(messages)) if use_fork else (),
                initial=(
                    mask_credentials(args["description"], agent._secrets),
                    mask_credentials(args["prompt"], agent._secrets),
                ),
                secrets=agent._secrets,
            )
            yield task_result(
                {
                    "member_id": member.id,
                    "member": member.name,
                    "path": member.path,
                    "branch": member.branch,
                    "status": member.status,
                }
            )
            return

        explicit_background = args.get("run_in_background", False)
        alias = args.get("name", "")
        if (
            type(explicit_background) is not bool
            or not isinstance(alias, str)
            or len(alias) > 64
        ):
            raise ValueError("run_in_background 需要布尔值，name 最多 64 个字符")
        name = args.get("subagent_type", "").strip()
        if name:
            role = catalog.find(name)
            if role is None:
                yield Result(
                    json.dumps(
                        {"error": "unknown_subagent_type", "subagent_type": name},
                        ensure_ascii=False,
                    ),
                    is_error=True,
                )
                return
        else:
            if not manager.enabled:
                raise ValueError("后台关闭，无法 Fork")
            role = Role("fork", "当前对话的独立任务", "", "builtin")
        background = manager.enabled and (
            not name or role.background or explicit_background
        )
        include_snapshot = fork_context or not name
        model = _resolve_model(agent, args.get("model"), role.model)
        if approval := _endpoint_approval(
            agent, model, args["description"], include_snapshot=include_snapshot
        ):
            yield Event(approval=approval)
            if not await _approved(approval, cancel):
                raise ValueError("未获准使用该模型服务")
        if cancel is not None and cancel.is_set():
            yield Result("已取消子任务", is_error=True)
            return
        runner = ChildRunner(
            agent,
            role,
            mode,
            messages=fork_messages(messages) if include_snapshot else None,
            fork=not name,
            model=model,
            approve=lambda task, request: _publish_approval(agent, task, request),
        )
        try:
            await runner.prime_workspace()
            if cancel is not None and cancel.is_set():
                raise ValueError("已取消子任务")
            task = manager.start(
                args["description"],
                runner,
                args["prompt"],
                name=alias.strip(),
                owner=owner,
                background=background,
                readonly=runner.mode is Mode.PLAN,
                cleanup=runner.close,
                finish_round=runner.workspace.finish,
                parent_cancel=cancel,
            )
        except BaseException:
            await runner.workspace.abort()
            runner.close()
            raise
        if background:
            yield task_result({"task_id": task.id, "status": "async_launched"})
            return
        yield Event(foreground_task=task)
        async with aclosing(_foreground(agent, task, cancel)) as updates:
            async for update in updates:
                yield update
    except (KeyError, TypeError, ValueError, WorktreeError) as error:
        yield Result(mask_credentials(str(error), agent._secrets), is_error=True)


def _resolve_model(
    agent: Agent, override: str | None, fallback: str
) -> ProviderConfig | None:
    wanted = fallback if override is None else override
    if wanted == "inherit":
        return None
    profiles = agent._fork_profiles
    if profiles is None:
        raise ValueError("子 Agent 模型需要匹配本机配置")
    chosen = profiles.resolve(wanted)
    return None if chosen is profiles.selected else chosen


def _endpoint_approval(
    agent: Agent,
    model: ProviderConfig | None,
    label: str,
    *,
    include_snapshot: bool = False,
) -> ApprovalRequest | None:
    profiles = agent._fork_profiles
    if (
        model is None
        or profiles is None
        or endpoint(model) == endpoint(profiles.selected)
    ):
        return None
    scheme, host, port, path = endpoint(model)
    context_description = (
        "当前主对话快照（含工具调用与回执）"
        if include_snapshot
        else "该角色可用的对话背景"
    )
    return ApprovalRequest(
        "agent",
        mask_credentials(label, agent._secrets),
        "子 Agent 将使用另一个模型服务",
        asyncio.get_running_loop().create_future(),
        f"目标 {scheme}://{host}:{port}{path}，会收到任务指令和{context_description}。",
        allow_forever=False,
    )


async def _approved(request: ApprovalRequest, cancel: asyncio.Event | None) -> bool:
    if cancel is None:
        return await request.respond is Outcome.ALLOW_ONCE
    stopping = asyncio.create_task(cancel.wait())
    try:
        await asyncio.wait(
            (request.respond, stopping), return_when=asyncio.FIRST_COMPLETED
        )
        return not cancel.is_set() and request.respond.result() is Outcome.ALLOW_ONCE
    finally:
        stopping.cancel()
        if not request.respond.done():
            request.respond.cancel()
        await asyncio.gather(stopping, return_exceptions=True)


def _publish_approval(agent: Agent, task: TaskRun, request: ApprovalRequest) -> None:
    request.respond.add_done_callback(lambda _: task.activity.set())
    task.activity.set()
    if agent._task_approval is not None:
        agent._task_approval(task, request)
    elif task.background:
        request.respond.set_result(Outcome.DENY_ONCE)


async def _foreground(
    agent: Agent, task: TaskRun, cancel: asyncio.Event | None
) -> AsyncGenerator[Event | Result, None]:
    assert agent._runtime is not None
    manager = agent._runtime.tasks
    shown = None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + AUTO_BACKGROUND_SECONDS
    stopping = asyncio.create_task(cancel.wait()) if cancel else None
    try:
        while not task.job.done() and not task.handoff.done():
            if cancel is not None and cancel.is_set():
                manager.cancel(task)
                break
            task.activity.clear()
            approval = task.approval
            pending = approval is not None and not approval.respond.done()
            if pending and approval is not shown and agent._task_approval is None:
                shown = approval
                yield Event(approval=approval)
                continue
            timeout = (
                max(0, deadline - loop.time())
                if manager.enabled and not pending
                else None
            )
            if timeout == 0 and manager.move(task, "timed_out_to_background"):
                break
            activity = asyncio.create_task(task.activity.wait())
            try:
                waits = (task.job, task.handoff, activity)
                if stopping is not None:
                    waits += (stopping,)
                await asyncio.wait(
                    waits, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                activity.cancel()
                await asyncio.gather(activity, return_exceptions=True)
        if task.handoff.done():
            status = task.handoff.result()
            result = task_result({"task_id": task.id, "status": status})
            if status == "moved_to_background":
                yield HandoffResult(result.content, task_id=task.id)
            else:
                yield result
        else:
            await manager.wait(task)
            yield Result(
                "\n".join(
                    filter(
                        None,
                        (
                            task.result or task.error or "子任务已取消",
                            worktree_message(task.workspace),
                        ),
                    )
                ),
                is_error=task.status != "completed",
            )
    finally:
        if stopping is not None:
            stopping.cancel()
            await asyncio.gather(stopping, return_exceptions=True)
        if not task.background and not task.job.done():
            manager.cancel(task)
            await manager.wait(task)
