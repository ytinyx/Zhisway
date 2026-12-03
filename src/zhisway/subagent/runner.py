from __future__ import annotations

import asyncio
import shutil
from collections.abc import Callable
from contextlib import aclosing, suppress
from typing import TYPE_CHECKING

from ..agent.runtime import SessionRuntime
from ..config import ProviderConfig, effective_context_window
from ..conversation import Conversation
from ..llm import Message, mask_credentials
from ..permission import Mode, Outcome, parse_mode
from ..tool import Registry
from .definition import Role
from .fork import FORK_BOILERPLATE
from .scope import CONTROL_TOOLS, scoped_registry

if TYPE_CHECKING:
    from ..agent import Agent
    from ..agent.event import ApprovalRequest
    from .tasks import TaskRun

ApprovalSink = Callable[["TaskRun", "ApprovalRequest"], None]


def effective_mode(parent: Mode, role: Role) -> Mode:
    mode, _ = parse_mode(role.permission_mode)
    if Mode.PLAN in (mode, parent):
        return Mode.PLAN
    if role.permission_mode == "dontAsk":
        return parent
    return min(parent, mode)


class ChildRunner:
    def __init__(
        self,
        parent: Agent,
        role: Role,
        mode: Mode,
        *,
        messages: list[Message] | None = None,
        fork: bool = False,
        model: ProviderConfig | None = None,
        approve: ApprovalSink | None = None,
    ) -> None:
        if parent._runtime is None:
            raise ValueError("子 Agent 需要父会话运行时")
        self.parent = parent
        self.role = role
        self.mode = effective_mode(mode, role)
        self.fork = fork
        self.model = model
        self.approve = approve
        self.parent_scope = parent._registry.names()
        if (allowed := parent._allowed_skills()) is not None:
            self.parent_scope &= allowed
        self._last_tools = frozenset()
        self.conversation = Conversation.from_messages(messages or [])
        owner = parent._runtime
        self.runtime = SessionRuntime(
            owner.session.fork(),
            effective_context_window(model) if model else owner.context_window,
            instructions=owner.instructions,
            hook_state=owner.hook_state.fork(),
        )
        self.runtime.reserve_tool_ids(
            [
                call
                for message in self.conversation.messages()
                for call in message.tool_calls
            ]
        )

    def close(self) -> None:
        with suppress(OSError, RuntimeError):
            directory = self.runtime.session.session_dir
            if directory.is_dir():
                shutil.rmtree(directory)

    def _scope(
        self, parent: Agent, mode: Mode, *, background: bool, fork: bool = False
    ) -> Registry:
        names = self.parent_scope
        if (allowed := parent._allowed_skills()) is not None:
            names &= allowed
        parent_view = parent._registry.scoped(names, keep_load_skill=False)
        return scoped_registry(
            parent_view,
            self.runtime.session.work_dir,
            self.role,
            background=background,
            readonly=mode is Mode.PLAN,
            fork=fork,
        )

    def validate_resume(self, parent: Agent, mode: Mode) -> None:
        current = self._scope(parent, mode, background=True).names()
        if self._last_tools and not current:
            raise ValueError("当前主回合无法提供原角色所需的工具范围")

    async def __call__(self, task: TaskRun, prompt: str) -> str:
        parent = self.parent
        provider = parent._provider
        owns_provider = self.model is not None
        if self.model is not None:
            if parent._fork_profiles is None:
                raise ValueError("缺少子模型配置")
            provider = parent._fork_profiles.open_provider(self.model)
        fork = self.fork and task.round == 1
        registry = self._scope(parent, self.mode, background=task.background, fork=fork)
        self._last_tools = registry.names() - CONTROL_TOOLS
        background_tools = self._scope(
            parent, self.mode, background=True, fork=fork
        ).names()
        try:
            child = parent._spawn_child(
                provider,
                registry,
                self.runtime,
                name=self.role.name,
                scope_limit=registry.names(),
                task=task,
                task_background_tools=background_tools,
                role=self.role,
            )
            text = (
                f"{FORK_BOILERPLATE}\n\n{prompt}"
                if self.fork and task.round == 1
                else prompt
            )
            outcome = None
            partial = ""
            async with aclosing(
                child.run(
                    self.conversation, text, self.mode, task.cancel, origin="command"
                )
            ) as updates:
                async for event in updates:
                    if event.approval is not None:
                        request = event.approval
                        request.task_id = task.id
                        task.approval = request
                        if self.approve is None or task.origin.startswith("hook:"):
                            request.respond.set_result(Outcome.DENY_ONCE)
                        else:
                            self.approve(task, request)
                    if event.usage is not None:
                        task.input_tokens += event.usage.input_tokens
                        task.output_tokens += event.usage.output_tokens
                    if event.tool is not None and event.tool.result is None:
                        task.tool_count += 1
                        task.last_activity = event.tool.name
                    if event.text:
                        partial = (partial + event.text)[-4096:]
                    if event.err is not None:
                        raise ValueError(
                            mask_credentials(str(event.err), parent._secrets)
                        )
                    if event.done:
                        outcome = event.outcome
            if task.cancel.is_set():
                raise asyncio.CancelledError
            if outcome != "success":
                detail = f"子任务未完成（{outcome or 'error'}）"
                if partial:
                    detail += f" · {mask_credentials(partial, parent._secrets)}"
                raise ValueError(detail)
            return mask_credentials(
                self.conversation.messages()[-1].content, parent._secrets
            )
        finally:
            if owns_provider:
                await provider.aclose()
