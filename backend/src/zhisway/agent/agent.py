import asyncio
import json
import shutil
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing, nullcontext, suppress
from itertools import groupby
from pathlib import Path
from time import perf_counter_ns
from typing import Any

from .. import __version__
from ..compact.compact import CompactEvent, ManageInput, TriggerKind, manage_context
from ..compact.const import MANUAL_SAFETY_MARGIN
from ..compact.state import SessionContext
from ..compact.summary_prompt import extract_summary
from ..compact.token import (
    estimate_tokens,
    remaining_message_bytes,
    request_overhead_bytes,
)
from ..config import effective_context_window
from ..conversation import Conversation
from ..hooks.engine import HookEngine, HookScope
from ..hooks.events import Event as HookEvent
from ..llm import (
    ROLE_TOOL,
    Message,
    PromptTooLongError,
    Provider,
    ProviderError,
    Request,
    StreamEvent,
    System,
    ToolCall,
    ToolDefinition,
    ToolResult,
    Usage,
    has_valid_tool_call_identities,
    mask_credentials,
)
from ..mcp.search import ToolSearch
from ..mcp.tool import McpTool, registered_server
from ..memory import render_recall
from ..permission import Decision, Mode, Outcome
from ..permission.blacklist import hits_blacklist
from ..permission.engine import Engine
from ..permission.sandbox import search_pattern_is_relative
from ..prompt import build_system_prompt
from ..prompt.environment import gather_environment
from ..prompt.reminder import deferred_tool_reminder, plan_reminder, system_reminder
from ..session import Origin, Record
from ..session import Outcome as TurnOutcome
from ..session.rewind import checkpoint_record
from ..skills import Skill, SkillError
from ..skills.executor import ForkProfiles, endpoint
from ..skills.install import InstallStage, fetch_package, source_origin
from ..skills.service import SkillService
from ..skills.summary import history_text, summary_request
from ..subagent.catalog import Catalog
from ..subagent.definition import Role
from ..subagent.dispatch import dispatch_task_call
from ..subagent.runner import ApprovalSink
from ..subagent.scope import CONTROL_TOOLS
from ..subagent.tasks import TaskRun
from ..teams.context import TeamContext
from ..tool import Registry, Result, parse_arguments
from ..tool.agent_tool import AgentTool, HandoffResult
from ..tool.bash import BASH_STARTED, BashTool
from ..tool.file_history import ACTIVE_HISTORY, FileHistory
from ..tool.read_file import ReadFileTool
from ..tool.registry import execute_tool
from ..tool.skill_script import SKILL_SCRIPT_STARTED, SkillScript
from ..tool.team_tools import NAMES as TEAM_TOOLS
from ..worktree.manager import Manager as WorktreeManager
from .event import ApprovalRequest, Event, ModelCallTiming, Phase, ToolEvent
from .runtime import SessionRuntime
from .turn import Turn

_CALL_ENDINGS = {"tool_use", "tool_calls", "stop"}
MAX_ITERATIONS = 25
PLAN_REMINDER_INTERVAL = 4
MAX_UNKNOWN_RUN = 3
NOTICE_MAX_ITER = "（已达最大迭代轮数 25，自动停止；可继续发消息推进。）"
NOTICE_UNKNOWN_TOOLS = "（连续多轮只请求到未注册的工具，自动停止。）"
NOTICE_STREAM_ERR = "（请求出错，本轮已中断。）"
NOTICE_CANCELLED = "（已取消。）"


class _TurnCancelled(Exception):
    pass


class Agent:
    def __init__(
        self,
        provider: Provider,
        registry: Registry,
        version: str = __version__,
        *,
        compact_provider: Provider | None = None,
        secrets: tuple[str, ...] = (),
        permission_engine: Engine | None = None,
        runtime: SessionRuntime | None = None,
        skills: SkillService | None = None,
        fork_profiles: ForkProfiles | None = None,
        file_runtime: SessionRuntime | None = None,
        file_session: SessionContext | None = None,
        ancestors: tuple[str, ...] = (),
        scope_limit: frozenset[str] | None = None,
        delegated_args: str | None = None,
        hooks: HookEngine | None = None,
        hook_scope_parent: HookScope | None = None,
        role: Role | None = None,
        task: TaskRun | None = None,
        task_background_tools: frozenset[str] = frozenset(),
        catalog: Catalog | None = None,
        task_approval: ApprovalSink | None = None,
        worktrees: WorktreeManager | None = None,
        open_worktrees: Callable[[], Awaitable[WorktreeManager | None]] | None = None,
        team: TeamContext | None = None,
        plan_approval_hint: str | None = None,
        observe_write=None,
        note_untracked=None,
    ) -> None:
        self._provider = provider
        self._compact_provider = (
            provider if compact_provider is None else compact_provider
        )
        self._team = team
        registry = team.registry(registry) if team is not None else registry
        self._base_registry = registry
        self._registry = registry
        self._secrets = secrets
        self._version = version
        self._permission_engine = permission_engine
        self._runtime = runtime
        self._skills = skills
        self._fork_profiles = fork_profiles
        self._file_runtime = file_runtime or runtime
        self._file_session = file_session
        self._ancestors = ancestors
        self._scope_limit = scope_limit
        self._delegated_args = delegated_args
        self._hooks = hooks
        self._hook_scope_parent = hook_scope_parent
        self._hook_scope: HookScope | None = None
        self._role = role
        self._task = task
        self._task_background_tools = task_background_tools
        self._catalog = catalog
        self._task_approval = task_approval
        self._worktrees = worktrees
        self._open_worktrees = open_worktrees
        self._plan_approval_hint = plan_approval_hint
        self._turn_id = ""
        self._observe_write = observe_write
        self._note_untracked = note_untracked

    def _spawn_child(
        self,
        provider: Provider,
        registry: Registry,
        runtime: SessionRuntime,
        *,
        name: str,
        scope_limit: frozenset[str] | None,
        delegated_args: str | None = None,
        profiles: ForkProfiles | None = None,
        role: Role | None = None,
        task: TaskRun | None = None,
        task_background_tools: frozenset[str] = frozenset(),
        checkout_engine: Engine | None = None,
        checkout_hooks: HookEngine | None = None,
        checkout_skills: SkillService | None = None,
        bound_checkout: bool = False,
        file_runtime: SessionRuntime | None = None,
        file_session: SessionContext | None = None,
        observe_write=None,
        note_untracked=None,
    ) -> "Agent":
        return Agent(
            provider,
            registry,
            self._version,
            secrets=self._secrets,
            permission_engine=checkout_engine
            if bound_checkout
            else self._permission_engine,
            runtime=runtime,
            skills=checkout_skills if bound_checkout else self._skills,
            fork_profiles=profiles or self._fork_profiles,
            file_runtime=file_runtime or self._file_runtime,
            file_session=file_session or self._file_session,
            ancestors=(*self._ancestors, name),
            scope_limit=scope_limit,
            delegated_args=delegated_args,
            hooks=checkout_hooks if bound_checkout else self._hooks,
            hook_scope_parent=self._hook_scope if task is None else None,
            role=role,
            task=task,
            task_background_tools=task_background_tools,
            worktrees=self._worktrees,
            plan_approval_hint=self._plan_approval_hint,
            observe_write=observe_write,
            note_untracked=note_untracked,
        )

    async def run(
        self,
        conv: Conversation,
        question: str,
        mode: Mode = Mode.NORMAL,
        cancel: asyncio.Event | None = None,
        *,
        origin: Origin = "user",
        skill: Skill | None = None,
        skill_args: str | None = None,
        submission_notes: tuple[tuple[int, str], ...] = (),
        turn_id: str | None = None,
        include_public_reasoning: bool = False,
        include_model_timing: bool = False,
        initial_subagent: ToolCall | None = None,
    ) -> AsyncGenerator[Event, None]:
        if initial_subagent is not None and (
            initial_subagent.name != "agent"
            or self._catalog is None
            or not isinstance(self._registry.get("agent"), AgentTool)
            or self._ancestors
            or skill is not None
        ):
            raise ValueError("只能为主回合指定子 Agent 派发")
        guard = self._runtime.lock if self._runtime is not None else nullcontext()
        async with guard:
            scope = (
                HookScope(
                    pending=list(submission_notes), parent=self._hook_scope_parent
                )
                if self._hooks is not None and self._runtime is not None
                else None
            )
            self._hook_scope = scope
            if skill is not None and skill.mode == "fork":
                stream = self._run_explicit_fork(
                    conv,
                    question,
                    skill,
                    skill_args or "",
                    mode,
                    cancel,
                    origin=origin,
                    turn_id=turn_id,
                    include_public_reasoning=include_public_reasoning,
                )
            else:
                stream = self._run(
                    conv,
                    question,
                    mode,
                    cancel,
                    origin,
                    skill_args,
                    turn_id,
                    initial_subagent,
                    include_public_reasoning=include_public_reasoning,
                    include_model_timing=include_model_timing,
                )
            if self._runtime and self._skills:
                self._registry = self._base_registry
                active = self._runtime.active_skills
                active.begin_turn()
                active.refresh(self._skills.versions())
                if skill is not None and skill.mode == "inline":
                    body = question if skill_args is None else skill.render(skill_args)
                    active.activate(skill, body)
            try:
                iteration = 1
                async with aclosing(stream) as events:
                    async for event in events:
                        if self._runtime and self._runtime.archive_notice:
                            notice, self._runtime.archive_notice = (
                                self._runtime.archive_notice,
                                "",
                            )
                            yield Event(notice=notice)
                        iteration = event.iter or iteration
                        if event.approval is not None:
                            if cancel is not None and cancel.is_set():
                                continue
                            yield event
                            if not self._ancestors:
                                await self._observe_hook_event(
                                    event, mode, cancel, iteration
                                )
                            continue
                        if not self._ancestors:
                            await self._observe_hook_event(
                                event, mode, cancel, iteration
                            )
                        yield event
            except asyncio.CancelledError:
                if self._runtime is not None and self._hooks is not None:
                    await self._runtime.hook_state.cancel_tasks(scope=self._hook_scope)
                await self._cancel_subagents()
                raise
            finally:
                if scope is not None:
                    scope.close()
                if (
                    cancel is not None
                    and cancel.is_set()
                    and self._runtime is not None
                    and self._hooks is not None
                ):
                    await self._runtime.hook_state.cancel_tasks(scope=self._hook_scope)
                if cancel is not None and cancel.is_set():
                    await self._cancel_subagents()
                self._hook_scope = None
                self._turn_id = ""

    async def _cancel_subagents(self) -> None:
        if self._runtime is not None and self._turn_id and self._task is None:
            await self._runtime.tasks.cancel_where(
                lambda task: task.owner == self._turn_id and task.cancel_with_parent
            )

    async def _observe_hook_event(
        self, event: Event, mode: Mode, cancel: asyncio.Event | None, iteration: int
    ) -> None:
        try:
            if event.approval is not None:
                await self._hook(
                    HookEvent.NOTIFICATION,
                    mode,
                    cancel,
                    kind="approval",
                    detail=event.approval.name,
                )
            elif event.err is not None:
                await self._hook(
                    HookEvent.NOTIFICATION,
                    mode,
                    cancel,
                    kind="stream_error",
                    detail=str(event.err),
                )
            elif event.done and event.outcome == "success":
                await self._hook(HookEvent.STOP, mode, cancel, iteration=iteration)
        except _TurnCancelled:
            return

    async def _hook(
        self,
        event: HookEvent,
        mode: Mode,
        cancel: asyncio.Event | None,
        *,
        scope: HookScope | None = None,
        **fields: Any,
    ) -> str | None:
        runtime, hooks = self._runtime, self._hooks
        owner = scope or self._hook_scope
        if runtime is None or hooks is None or owner is None or not hooks.rules[event]:
            return None
        return await _interruptible(
            hooks.dispatch(
                event,
                runtime.hook_state,
                owner,
                runtime.session.session_id,
                str(mode),
                **(
                    {
                        "_owner": self._turn_id,
                        "_child": bool(self._ancestors),
                        "_source": self,
                    }
                    if self._catalog is not None or self._ancestors
                    else {}
                ),
                **fields,
            ),
            cancel,
        )

    async def _attempt_hooks(
        self,
        question: str,
        mode: Mode,
        cancel: asyncio.Event | None,
        iteration: int,
        attempt: int,
    ) -> tuple[str, ...]:
        if self._hooks is None or self._ancestors:
            return ()
        scope = HookScope(parent=self._hook_scope)
        try:
            await self._hook(
                HookEvent.PRE_USER_MESSAGE,
                mode,
                cancel,
                scope=scope,
                prompt=question,
                iteration=iteration,
                attempt=attempt,
            )
            await asyncio.sleep(0)
            return scope.take()
        finally:
            scope.close()

    def _take_hook_notes(self, *, session: bool = False) -> tuple[str, ...]:
        if self._hooks is None or self._runtime is None:
            return ()
        notes = self._runtime.hook_state.waiting.take() if session else ()
        return notes + (self._hook_scope.take() if self._hook_scope is not None else ())

    def _fit_hook_notes(
        self,
        standard: str,
        notes: tuple[str, ...],
        messages: list[Message],
        system: System,
        definitions: list[ToolDefinition],
    ) -> str:
        runtime = self._runtime
        if not notes or runtime is None:
            return standard
        budget = remaining_message_bytes(
            messages, runtime.context_window - MANUAL_SAFETY_MARGIN
        )
        budget -= request_overhead_bytes(system, definitions, standard)
        return self._with_hook_notes(standard, notes, budget)

    @staticmethod
    def _with_hook_notes(standard: str, notes: tuple[str, ...], budget: int) -> str:
        prefix, suffix = "<hook-reminder>\n", "\n</hook-reminder>"
        size = budget - len(system_reminder(prefix + suffix)) - 2
        if not notes or size <= 0:
            return standard
        body = (
            "\n\n".join(notes).encode("utf-8")[:size].decode("utf-8", errors="ignore")
        )
        return "\n\n".join(
            filter(None, (standard, system_reminder(prefix + body + suffix)))
        )

    async def _run(
        self,
        conv: Conversation,
        question: str,
        mode: Mode,
        cancel: asyncio.Event | None,
        origin: Origin,
        skill_args: str | None,
        turn_id: str | None = None,
        initial_subagent: ToolCall | None = None,
        *,
        include_public_reasoning: bool = False,
        include_model_timing: bool = False,
    ) -> AsyncGenerator[Event, None]:
        runtime = self._runtime
        if self._team is not None:
            self._team.bind(self, mode)
        turn = Turn(conv, runtime, self._provider, question, origin, turn_id)
        self._turn_id = turn.id
        await self._checkpoint(question)
        staged = turn.staged
        await turn.append(Message("user", question))
        initial_anchor = (
            (runtime.anchor, runtime.anchor_len, runtime.anchor_overhead_bytes)
            if runtime
            else (0, 0, None)
        )
        try:
            entries = ()
            if initial_subagent is not None:
                system = System()
            elif runtime and runtime.memory and turn.real_user:
                system, entries = await _interruptible(
                    asyncio.gather(
                        self._request_system(None),
                        runtime.memory.recall_entries(
                            self._provider, runtime.context_window, question
                        ),
                    ),
                    cancel,
                )
            else:
                system = await self._request_system(cancel)
        except _TurnCancelled:
            await turn.finish(NOTICE_CANCELLED, "cancelled")
            yield Event(notice=NOTICE_CANCELLED, done=True, outcome="cancelled")
            return
        unknown_run = 0

        iterations = self._role.max_turns if self._role is not None else MAX_ITERATIONS
        for iteration in range(1, iterations + 1):
            yield Event(iter=iteration)
            self._refresh_tool_scope()
            definitions = self._definitions(mode)
            if self._task is not None and iteration > 1:
                definitions = [item for item in definitions if item.name != "agent"]
            published = {definition.name for definition in definitions}
            standard = self._request_reminder(mode, iteration)
            reminder = self._with_restore_reminder(standard)
            try:
                if initial_subagent is not None:
                    if cancel is not None and cancel.is_set():
                        raise _TurnCancelled
                    # A desktop role selection supplies the first and only parent tool call.
                    pieces, calls, usage, overhead = [], [initial_subagent], None, 0
                    terminal = StreamEvent(done=True, finish_reason="tool_calls")
                else:
                    if iteration > 1 and runtime and (runtime.memory or self._skills):
                        system = await self._system_with_index(
                            system.environment, cancel
                        )
                    scoped_system = self._skill_system(system)
                    first = iteration == 1 and not self._ancestors
                    initial_notes = (
                        runtime.hook_state.waiting.ready()
                        if first and runtime and self._hooks
                        else ()
                    )
                    base_notes = self._take_hook_notes()
                    prompt = question if skill_args is None else skill_args
                    attempt_notes = await self._attempt_hooks(
                        prompt, mode, cancel, iteration, 1
                    )
                    reminder = self._fit_hook_notes(
                        reminder,
                        initial_notes + base_notes + attempt_notes,
                        staged.messages(),
                        scoped_system,
                        definitions,
                    )
                    overhead = request_overhead_bytes(
                        scoped_system, definitions, reminder
                    )
                    async with aclosing(
                        self._manage(
                            staged,
                            definitions,
                            TriggerKind.AUTO,
                            cancel,
                            overhead=overhead,
                            turn_id=turn.id,
                            mode=mode,
                        )
                    ) as updates:
                        async for update in updates:
                            yield Event(compact=update)
                for attempt in range(0 if initial_subagent is not None else 2):
                    if cancel is not None and cancel.is_set():
                        raise _TurnCancelled
                    if attempt:
                        base_notes += self._take_hook_notes()
                        attempt_notes = await self._attempt_hooks(
                            prompt, mode, cancel, iteration, attempt + 1
                        )
                    messages = staged.messages()
                    reminder = self._with_restore_reminder(standard)
                    session_notes = (
                        runtime.hook_state.waiting.ready()
                        if first and not attempt and runtime and self._hooks
                        else ()
                    )
                    base_notes = session_notes + base_notes + self._take_hook_notes()
                    reminder = self._fit_hook_notes(
                        reminder,
                        base_notes + attempt_notes,
                        messages,
                        scoped_system,
                        definitions,
                    )
                    reminder = self._fit_recall(
                        messages, scoped_system, definitions, reminder, entries
                    )
                    if not attempt:
                        notices = ()
                        if first and runtime is not None and self._catalog is not None:
                            budget = remaining_message_bytes(
                                messages, runtime.context_window - MANUAL_SAFETY_MARGIN
                            ) - request_overhead_bytes(
                                scoped_system, definitions, reminder
                            )
                            overhead_now = request_overhead_bytes(
                                scoped_system, definitions, reminder
                            )
                            if runtime.anchor or runtime.anchor_len:
                                anchored = remaining_message_bytes(
                                    messages[runtime.anchor_len :],
                                    runtime.context_window
                                    - runtime.anchor
                                    - MANUAL_SAFETY_MARGIN,
                                ) - (
                                    overhead_now - (runtime.anchor_overhead_bytes or 0)
                                )
                                budget = min(budget, anchored)
                            wrapper = len(system_reminder("").encode("utf-8")) + 2
                            notices = runtime.tasks.notices.select(budget - wrapper)
                    if notices:
                        reminder = "\n\n".join(
                            filter(
                                None,
                                (
                                    reminder,
                                    system_reminder(
                                        "\n\n".join(item.text for item in notices)
                                    ),
                                ),
                            )
                        )
                    inbox = None
                    if self._team is not None and runtime is not None:
                        available = remaining_message_bytes(
                            messages, runtime.context_window - MANUAL_SAFETY_MARGIN
                        ) - request_overhead_bytes(scoped_system, definitions, reminder)
                        inbox = self._team.snapshot(max(0, min(available - 100, 12000)))
                        if inbox.text:
                            reminder = "\n\n".join(
                                filter(None, (reminder, system_reminder(inbox.text)))
                            )
                    overhead = request_overhead_bytes(
                        scoped_system, definitions, reminder
                    )
                    if (
                        self._ancestors
                        and runtime is not None
                        and estimate_tokens(0, messages, 0, extra_bytes=overhead)
                        > runtime.context_window - MANUAL_SAFETY_MARGIN
                    ):
                        terminal = StreamEvent(err=PromptTooLongError())
                        break
                    request = Request(
                        messages,
                        definitions,
                        scoped_system,
                        reminder,
                        purpose="subagent"
                        if self._task is not None
                        or (self._team is not None and self._team.member is not None)
                        else ("skill_fork" if self._ancestors else "chat"),
                        include_public_reasoning=include_public_reasoning,
                        on_dispatch=(
                            lambda captured=(notices if not attempt else ()), delivery=inbox: (
                                self._confirm_dispatch(captured, delivery)
                            )
                        )
                        if (notices and not attempt)
                        or (inbox is not None and (inbox.ids or self._team.dispatched))
                        else None,
                    )
                    if runtime:
                        if session_notes:
                            runtime.hook_state.waiting.take()
                        runtime.restore_reminder = ""
                    pieces: list[str] = []
                    calls: list[ToolCall] = []
                    terminal: StreamEvent | None = None
                    usage = None
                    measure = include_model_timing and request.purpose == "chat"
                    started_ns = perf_counter_ns()
                    delivered_ns = 0
                    first_token_ns = None
                    try:
                        async with aclosing(
                            self._stream_once(request, cancel)
                        ) as events:
                            async for event in events:
                                received_ns = perf_counter_ns()
                                elapsed_ns = received_ns - started_ns - delivered_ns
                                if include_public_reasoning and event.public_reasoning:
                                    yield Event(public_reasoning=event.public_reasoning)
                                if event.text:
                                    if first_token_ns is None and event.text.strip():
                                        first_token_ns = elapsed_ns
                                    pieces.append(event.text)
                                    yield Event(text=event.text)
                                calls.extend(event.tool_calls)
                                if event.usage is not None:
                                    usage = event.usage
                                    yield Event(
                                        usage=usage,
                                        model_call=ModelCallTiming(
                                            elapsed_ns, first_token_ns
                                        )
                                        if measure
                                        else None,
                                    )
                                delivered_ns += perf_counter_ns() - received_ns
                                if event.err is not None or event.done:
                                    terminal = event
                                    break
                    except _TurnCancelled:
                        raise
                    except Exception:  # noqa: BLE001
                        terminal = StreamEvent(err=ProviderError("request"))
                    if measure and usage is None:
                        yield Event(
                            model_call=ModelCallTiming(
                                perf_counter_ns() - started_ns - delivered_ns,
                                first_token_ns,
                            ),
                        )
                    if (
                        attempt
                        or runtime is None
                        or terminal is None
                        or not isinstance(terminal.err, PromptTooLongError)
                    ):
                        break
                    new_estimate = None
                    async with aclosing(
                        self._manage(
                            staged,
                            definitions,
                            TriggerKind.EMERGENCY,
                            cancel,
                            overhead=overhead,
                            turn_id=turn.id,
                            mode=mode,
                        )
                    ) as updates:
                        async for update in updates:
                            new_estimate = update.after_tokens
                            yield Event(compact=update)
                    if (
                        new_estimate is None
                        or new_estimate >= runtime.context_window - MANUAL_SAFETY_MARGIN
                    ):
                        break
            except _TurnCancelled:
                await turn.finish(NOTICE_CANCELLED, "cancelled")
                yield Event(notice=NOTICE_CANCELLED, done=True, outcome="cancelled")
                return
            except Exception:  # noqa: BLE001
                terminal = StreamEvent(err=ProviderError("request"))

            if terminal is None or terminal.err is not None:
                error = terminal.err if terminal is not None else None
                await self._settle_failed_turn(turn, initial_anchor)
                yield Event(
                    done=True,
                    outcome="error",
                    err=error
                    if isinstance(error, ProviderError)
                    else ProviderError("request"),
                )
                return
            text = "".join(pieces)
            if not calls:
                if terminal.finish_reason in ("tool_calls", "tool_use"):
                    await self._settle_failed_turn(turn, initial_anchor)
                    yield Event(
                        err=ProviderError("protocol"), done=True, outcome="error"
                    )
                    return
                outcome: TurnOutcome = (
                    "success"
                    if terminal.finish_reason in ("stop", "end_turn", "stop_sequence")
                    else "truncated"
                )
                replay = terminal.reasoning_replay
                if not text.strip():
                    if outcome == "success":
                        outcome = "empty"
                    text = (
                        "本轮工具已执行，可以继续提问"
                        if staged.last_role() == ROLE_TOOL
                        else "模型未返回正文"
                    )
                    # The synthesized answer has a different layout from the native blocks.
                    if replay is not None and replay.blocks:
                        replay = None
                    yield Event(text=text)
                await turn.finish(text, outcome, reasoning_replay=replay)
                self._observe_usage(usage, conv, overhead)
                yield Event(done=True, outcome=outcome)
                return

            if (
                terminal.tool_batch_complete is False
                or not _complete_batch(calls, terminal.finish_reason)
                or (runtime is not None and not runtime.reserve_tool_ids(calls))
            ):
                await self._settle_failed_turn(turn, initial_anchor)
                yield Event(err=ProviderError("protocol"), done=True, outcome="error")
                return

            prepared = [self._prepare_call(call) for call in calls]
            await turn.append(
                Message(
                    "assistant",
                    text,
                    tool_calls=[item[1] for item in prepared],
                    reasoning_replay=terminal.reasoning_replay,
                )
            )
            self._observe_usage(usage, staged, overhead)
            positions = list(range(len(calls)))
            results: list[ToolResult] = []
            for read_only, indices in groupby(
                positions,
                key=lambda index: (
                    self._registry.is_read_only(calls[index].name)
                    and calls[index].name != "load_skill"
                    and calls[index].name not in CONTROL_TOOLS
                ),
            ):
                ordered = list(indices)
                batches = [ordered] if read_only else ([index] for index in ordered)
                for batch in batches:
                    if cancel is not None and cancel.is_set():
                        break
                    self._refresh_tool_scope()
                    descriptions = [
                        (
                            mask_credentials(calls[index].name, self._secrets),
                            prepared[index][0],
                        )
                        for index in batch
                    ]
                    for index, (name, args) in zip(batch, descriptions, strict=True):
                        yield Event(
                            tool=ToolEvent(
                                Phase.START,
                                name,
                                args,
                                call_id=calls[index].id,
                                file_path=prepared[index][3],
                            )
                        )
                    refused: dict[int, Result] = {}
                    denied: set[int] = set()
                    executable: dict[int, ToolCall | None] = {}
                    for index, (name, args) in zip(batch, descriptions, strict=True):
                        if cancel is not None and cancel.is_set():
                            break
                        if parameter_error := prepared[index][2]:
                            refused[index] = parameter_error
                            executable[index] = None
                            continue
                        call = calls[index]
                        bound = self._bind_call(call)
                        executable[index] = bound
                        try:
                            refusal = await self._pre_tool_hook(
                                bound, published, mode, cancel
                            )
                        except _TurnCancelled:
                            break
                        if refusal:
                            refused[index] = Result(refusal, is_error=True)
                            continue
                        decision, reason = self._check_permission(
                            mode, bound or call, published=published
                        )
                        if bound is None:
                            reason = reason or "无法验证文件路径"
                            decision = Decision.DENY
                        if decision is Decision.DENY:
                            if bound is not None:
                                denied.add(index)
                            refused[index] = Result(
                                mask_credentials(reason, self._secrets), is_error=True
                            )
                        elif decision is Decision.ASK:
                            tool = self._registry.get(call.name)
                            one_time = (
                                getattr(tool, "requires_confirmation", False)
                                or (
                                    self._team is not None
                                    and self._team.confirmation(bound or call)
                                )
                                or call.name
                                in {
                                    "task_stop",
                                    "send_message",
                                }
                            )
                            respond = asyncio.get_running_loop().create_future()
                            yield Event(
                                approval=ApprovalRequest(
                                    name,
                                    args,
                                    mask_credentials(reason, self._secrets),
                                    respond,
                                    self._approval_details(bound or call),
                                    allow_forever=not one_time,
                                    call_id=call.id,
                                    allow_rule=self._allow_rule(bound or call)
                                    if not one_time
                                    else "",
                                    operation_dir=str(tool.operation_dir)
                                    if isinstance(tool, BashTool)
                                    else "",
                                )
                            )
                            try:
                                outcome = await _interruptible(respond, cancel)
                            except _TurnCancelled:
                                break
                            if outcome is Outcome.DENY_ONCE:
                                denied.add(index)
                                refused[index] = Result(
                                    "用户拒绝了本次工具调用", is_error=True
                                )
                            elif self._bind_call(call) != bound:
                                refused[index] = Result(
                                    "批准的文件路径已变化", is_error=True
                                )
                            elif (
                                outcome is Outcome.ALLOW_FOREVER
                                and not one_time
                                and not await self._persist_allow(bound or call)
                            ):
                                yield Event(notice="本次已允许，永久规则保存失败。")
                    cancelled_result = Result(NOTICE_CANCELLED, is_error=True)
                    if cancel is not None and cancel.is_set():
                        batch_results = [(cancelled_result, None)] * len(batch)
                    elif (
                        self._catalog is not None
                        and runtime is not None
                        and len(batch) == 1
                        and calls[batch[0]].name in CONTROL_TOOLS
                        and batch[0] not in refused
                        and calls[batch[0]].name in published
                    ):
                        # Direct desktop dispatch supplies the new task separately.
                        snapshot = (
                            conv if initial_subagent is not None else staged
                        ).messages()
                        if results:
                            snapshot.append(
                                Message(ROLE_TOOL, tool_results=list(results))
                            )
                        result = Result("子任务操作未完成", is_error=True)
                        async with aclosing(
                            dispatch_task_call(
                                self, calls[batch[0]], snapshot, turn.id, mode, cancel
                            )
                        ) as updates:
                            async for update in updates:
                                if isinstance(update, Result):
                                    result = update
                                else:
                                    yield update
                        batch_results = [(result, None)]
                    elif (
                        self._skills is not None
                        and self._runtime is not None
                        and len(batch) == 1
                        and calls[batch[0]].name in ("load_skill", "install_skill")
                        and batch[0] not in refused
                    ):
                        call = calls[batch[0]]
                        result = Result("技能调用没有完成", is_error=True)
                        args = (
                            self._delegated_args
                            if self._delegated_args is not None
                            else (question if skill_args is None else skill_args)
                        )
                        operation = (
                            self._load_skill(call, args, conv.messages(), mode, cancel)
                            if call.name == "load_skill"
                            else self._install_skill(call, cancel)
                        )
                        async with aclosing(operation) as updates:
                            async for update in updates:
                                if isinstance(update, Result):
                                    result = update
                                else:
                                    yield update
                        batch_results = [(result, None)]
                    else:
                        tasks = [
                            asyncio.create_task(
                                self._execute_timed(
                                    calls[index],
                                    executable[index],
                                    refused.get(index),
                                    mode,
                                )
                            )
                            for index in batch
                        ]
                        try:
                            await _interruptible(
                                asyncio.gather(*tasks, return_exceptions=True), cancel
                            )
                        except _TurnCancelled:
                            pass
                        batch_results = [
                            (cancelled_result, None)
                            if task.cancelled()
                            else task.result()
                            for task in tasks
                        ]
                    for index, (result, execution_ns), (name, args) in zip(
                        batch, batch_results, descriptions, strict=True
                    ):
                        bound = executable.get(index)
                        if (
                            self._runtime is not None
                            and result.file_content is not None
                            and bound is not None
                            and bound.name == "read_file"
                        ):
                            values = parse_arguments(bound.input)
                            path = values.get("path")
                            if isinstance(path, str):
                                offset = values.get("offset", 0)
                                self._runtime.record_read(
                                    calls[index].id,
                                    path,
                                    result.file_content,
                                    start_line=offset + 1 if type(offset) is int else 1,
                                )
                        results.append(
                            ToolResult(calls[index].id, result.content, result.is_error)
                        )
                        if isinstance(result, HandoffResult):
                            results.extend(
                                ToolResult(
                                    call.id,
                                    "主回合已移交，工具尚未执行。",
                                    is_error=True,
                                )
                                for call in calls[len(results) :]
                            )
                            await turn.append(Message(ROLE_TOOL, tool_results=results))
                            await turn.handoff()
                            yield Event(
                                tool=ToolEvent(
                                    Phase.END,
                                    name,
                                    args,
                                    result,
                                    calls[index].id,
                                    execution_ns=execution_ns,
                                )
                            )
                            yield Event(
                                notice=f"子 Agent 已转后台 · {result.task_id}",
                                done=True,
                                outcome="handed_off",
                            )
                            return
                        if (
                            calls[index].name in published
                            and result is not cancelled_result
                        ):
                            try:
                                await self._hook(
                                    HookEvent.POST_TOOL_USE,
                                    mode,
                                    cancel,
                                    **self._tool_hook_fields(bound or calls[index]),
                                    tool_result=result.content,
                                    is_error=result.is_error,
                                )
                            except _TurnCancelled:
                                pass
                        status = (
                            "cancelled"
                            if result is cancelled_result
                            else "denied"
                            if index in denied
                            else "failed"
                            if result.is_error or result.exit_code not in (None, 0)
                            else "succeeded"
                        )
                        yield Event(
                            tool=ToolEvent(
                                Phase.END,
                                name,
                                args,
                                result,
                                calls[index].id,
                                status,
                                file_path=prepared[index][3],
                                execution_ns=execution_ns,
                            )
                        )
                if cancel is not None and cancel.is_set():
                    break

            results.extend(
                ToolResult(call.id, NOTICE_CANCELLED, is_error=True)
                for call in calls[len(results) :]
            )
            await turn.append(Message(ROLE_TOOL, tool_results=results))
            if cancel is not None and cancel.is_set():
                await turn.finish(NOTICE_CANCELLED, "cancelled")
                yield Event(notice=NOTICE_CANCELLED, done=True, outcome="cancelled")
                return

            if initial_subagent is not None:
                result = results[0]
                outcome = "error" if result.is_error else "success"
                await turn.finish(result.content, outcome)
                yield Event(text=result.content, done=True, outcome=outcome)
                return

            if all(self._registry.get(call.name) is None for call in calls):
                unknown_run += 1
            else:
                unknown_run = 0
            if unknown_run >= MAX_UNKNOWN_RUN:
                await turn.finish(NOTICE_UNKNOWN_TOOLS, "limit")
                yield Event(notice=NOTICE_UNKNOWN_TOOLS, done=True, outcome="limit")
                return

        notice = (
            NOTICE_MAX_ITER
            if self._role is None
            else f"（子 Agent 已达最大迭代轮数 {iterations}。）"
        )
        await turn.finish(notice, "limit")
        yield Event(notice=notice, done=True, outcome="limit")

    async def _checkpoint(self, question: str) -> None:
        runtime = self._runtime
        if runtime is None or runtime.writer is None:
            return
        try:
            runtime.file_head = await asyncio.to_thread(
                FileHistory(runtime.session).checkpoint_head
            )
        except (OSError, RuntimeError, ValueError):
            runtime.file_head = (
                f"{runtime.session.checkout_id}:" if runtime.session.checkout_id else ""
            ) + "f" * 32
        await runtime.archive(checkpoint_record(question, runtime.file_head))

    async def _run_explicit_fork(
        self,
        conv: Conversation,
        marker: str,
        skill: Skill,
        args: str,
        mode: Mode,
        cancel: asyncio.Event | None,
        *,
        origin: Origin,
        turn_id: str | None,
        include_public_reasoning: bool,
    ) -> AsyncGenerator[Event, None]:
        history = conv.messages()
        turn = Turn(conv, self._runtime, self._provider, marker, origin, turn_id)
        self._turn_id = turn.id
        await self._checkpoint(marker)
        await turn.append(Message("user", marker))
        result = Result("技能调用没有完成", is_error=True)
        async with aclosing(
            self._fork(
                skill,
                args,
                history,
                mode,
                cancel,
                live=True,
                include_public_reasoning=include_public_reasoning,
            )
        ) as events:
            async for event in events:
                if isinstance(event, Result):
                    result = event
                else:
                    yield event
        if cancel is not None and cancel.is_set():
            await turn.finish(NOTICE_CANCELLED, "cancelled")
            yield Event(notice=NOTICE_CANCELLED, done=True, outcome="cancelled")
        elif result.is_error:
            await turn.finish(result.content, "error")
            yield Event(notice=result.content, done=True, outcome="error")
        else:
            await turn.finish(result.content, "success")
            yield Event(done=True, outcome="success")

    async def _load_skill(
        self,
        call: ToolCall,
        args: str,
        history: list[Message],
        mode: Mode,
        cancel: asyncio.Event | None,
    ) -> AsyncGenerator[Event | Result, None]:
        assert self._skills is not None and self._runtime is not None
        try:
            skill = self._skills.skill(parse_arguments(call.input)["name"])
            if self._task is not None and skill.mode == "fork":
                raise SkillError("隔离技能须由主 Agent 发起")
            if skill.name in self._ancestors:
                raise SkillError("检测到技能循环调用")
            if skill.mode == "inline":
                self._runtime.active_skills.activate(skill, skill.render(args))
                suffix = " 技能模型配置只对 fork 生效。" if skill.model else ""
                yield Result(f"已激活技能 {skill.name}。{suffix}")
                return
        except SkillError as error:
            yield Result(mask_credentials(str(error), self._secrets), is_error=True)
            return
        async with aclosing(self._fork(skill, args, history, mode, cancel)) as events:
            async for event in events:
                yield event

    async def _install_skill(
        self, call: ToolCall, cancel: asyncio.Event | None
    ) -> AsyncGenerator[Event | Result, None]:
        service = self._skills
        assert service is not None
        source = parse_arguments(call.input)["source"]
        stage = None
        try:
            package = await _interruptible(fetch_package(source), cancel)
            stage = InstallStage(
                service.catalog.user_directory, package, service.registry.names()
            )
            prepared = stage.prepare()
            name = prepared.skill.name
            service.check_install_name(name)
            if prepared.previous is not None:
                respond = asyncio.get_running_loop().create_future()
                yield Event(
                    approval=ApprovalRequest(
                        "install_skill",
                        name,
                        "用户目录已安装同名技能",
                        respond,
                        f"覆盖用户技能 /{name}。新版本会替换该目录内的文件。",
                        allow_forever=False,
                    )
                )
                if await _interruptible(respond, cancel) is Outcome.DENY_ONCE:
                    raise SkillError("用户拒绝覆盖已安装技能")
            if cancel is not None and cancel.is_set():
                raise _TurnCancelled
            stage.publish(prepared)
            service.reload()
            winner = service.catalog.find(name)
            suffix = (
                " 当前项目仍使用同名项目技能。"
                if winner and winner.source == "project"
                else ""
            )
            yield Result(f"已安装 /{name}。{suffix}")
        except _TurnCancelled:
            yield Result(NOTICE_CANCELLED, is_error=True)
        except (OSError, RuntimeError, ValueError) as error:
            message = (
                str(error) if isinstance(error, SkillError) else "技能包无法安全安装"
            )
            yield Result(mask_credentials(message, self._secrets), is_error=True)
        finally:
            if stage is not None:
                stage.close()

    async def _fork(
        self,
        skill: Skill,
        args: str,
        history: list[Message],
        mode: Mode,
        cancel: asyncio.Event | None,
        *,
        live: bool = False,
        include_public_reasoning: bool = False,
    ) -> AsyncGenerator[Event | Result, None]:
        runtime, service, profiles = self._runtime, self._skills, self._fork_profiles
        if runtime is None or service is None:
            yield Result("技能执行需要会话运行时", is_error=True)
            return
        if skill.name in self._ancestors or len(self._ancestors) >= 3:
            yield Result("技能循环调用或隔离深度超过 3 层", is_error=True)
            return
        provider = self._provider
        child_session = None
        child_window = runtime.context_window
        child_profiles = profiles
        try:
            if skill.model is not None:
                if profiles is None:
                    raise SkillError("技能模型需要在本机配置中声明")
                chosen = profiles.resolve(skill.model)
                if endpoint(chosen) != endpoint(profiles.selected):
                    scheme, host, port, path = endpoint(chosen)
                    target = f"{scheme}://{host}:{port}{path}"
                    respond = asyncio.get_running_loop().create_future()
                    yield Event(
                        approval=ApprovalRequest(
                            "skill_fork",
                            skill.name,
                            "技能将使用另一个模型服务",
                            respond,
                            mask_credentials(
                                f"目标 {target}\n背景范围 {skill.context}，以及本次技能指令与参数。",
                                self._secrets,
                            ),
                            allow_forever=False,
                        )
                    )
                    if await _interruptible(respond, cancel) is Outcome.DENY_ONCE:
                        raise SkillError("用户拒绝向该模型服务发送技能背景")
                if chosen is not profiles.selected:
                    provider = profiles.open_provider(chosen)
                    child_window = effective_context_window(chosen)
                    child_profiles = ForkProfiles(
                        profiles.available, chosen, profiles.open_provider
                    )
            messages = history_text(history, skill.context)
            if skill.context == "full":
                request = summary_request(messages, runtime.context_window)
                pieces: list[str] = []
                final = None
                async with aclosing(self._stream_once(request, cancel)) as stream:
                    async for update in stream:
                        pieces.append(update.text)
                        if update.usage is not None:
                            yield Event(usage=update.usage)
                        if update.err or update.done:
                            final = update
                            break
                summary = extract_summary("".join(pieces))
                if (
                    final is None
                    or final.err is not None
                    or not summary
                    or final.tool_calls
                    or final.finish_reason not in ("stop", "end_turn", "stop_sequence")
                ):
                    raise SkillError("模型没有返回完整的隔离背景摘要")
                if estimate_tokens(0, [Message("user", summary)], 0) > (
                    request.max_output_tokens or 0
                ):
                    raise SkillError("隔离背景摘要超过输出预算")
                messages = [
                    Message("user", "隔离任务的历史摘要，仅供参考。\n" + summary)
                ]

            allowed = self._allowed_skills()
            if skill.allowed_tools:
                declared = frozenset(
                    skill.tool_name(name) for name in skill.allowed_tools
                )
                allowed = declared if allowed is None else allowed & declared
            definitions = (
                SkillScript(skill, spec, runtime.session.work_dir)
                for spec in skill.tools
            )
            view = self._registry.scoped(
                allowed,
                definitions,
                inherit_active=False,
            )
            child_session = runtime.session.fork()
            child_runtime = SessionRuntime(
                child_session,
                child_window,
                instructions=runtime.instructions,
                hook_state=runtime.hook_state.fork(),
            )
            child = self._spawn_child(
                provider,
                view,
                child_runtime,
                name=skill.name,
                profiles=child_profiles,
                scope_limit=allowed,
                delegated_args=args,
                observe_write=self._observe_write,
                note_untracked=self._note_untracked,
            )
            child_conv = Conversation.from_messages(messages)
            async with aclosing(
                child.run(
                    child_conv,
                    skill.render(args),
                    mode,
                    cancel,
                    origin="command",
                    include_public_reasoning=include_public_reasoning,
                )
            ) as stream:
                async for event in stream:
                    if event.err is not None:
                        if live:
                            await self._observe_hook_event(event, mode, cancel, 1)
                        if isinstance(event.err, PromptTooLongError):
                            raise SkillError("隔离任务输入超过技能模型的窗口预算")
                        raise SkillError("隔离技能的模型请求失败")
                    if event.notice and event.done:
                        raise SkillError(event.notice)
                    if event.done and event.outcome != "success":
                        if event.outcome == "truncated":
                            raise SkillError("隔离技能的模型回复被截断")
                        raise SkillError("隔离技能返回空结果")
                    if not live:
                        event.text = ""
                    if not event.done:
                        yield event
            if (
                child_conv.length() <= len(messages)
                or child_conv.last_role() != "assistant"
            ):
                raise SkillError("隔离技能未生成最终结果")
            text = child_conv.messages()[-1].content
            if not text.strip():
                raise SkillError("隔离技能返回空结果")
            yield Result(mask_credentials(text, self._secrets))
        except _TurnCancelled:
            yield Result(NOTICE_CANCELLED, is_error=True)
        except (SkillError, ProviderError, OSError) as error:
            yield Result(mask_credentials(str(error), self._secrets), is_error=True)
        finally:
            if provider is not self._provider:
                await provider.aclose()
            if child_session is not None:
                with suppress(OSError, RuntimeError):
                    directory = child_session.session_dir
                    if directory.exists():
                        shutil.rmtree(directory)

    def _refresh_tool_scope(self) -> None:
        if self._runtime is None or self._skills is None:
            return
        active = self._runtime.active_skills
        if not active.running:
            self._registry = self._base_registry
            return
        tools = (
            SkillScript(skill, spec, self._skills.catalog.work_dir)
            for skill in active.current()
            for spec in skill.tools
        )
        allowed = self._allowed_skills()
        self._registry = self._base_registry.scoped(
            allowed, tools, active=self._registry.active_names()
        )

    def _allowed_skills(self) -> frozenset[str] | None:
        allowed = (
            self._runtime.active_skills.allowed if self._runtime is not None else None
        )
        if self._scope_limit is None:
            return allowed
        return self._scope_limit if allowed is None else self._scope_limit & allowed

    def _definitions(self, mode: Mode) -> list[ToolDefinition]:
        if self._team is not None:
            mode = self._team.effective_mode(mode)
        definitions = (
            self._registry.read_only_definitions()
            if mode is Mode.PLAN
            else self._registry.definitions()
        )
        if self._team is not None:
            if mode is Mode.PLAN and self._team.member is not None:
                definitions.extend(
                    item
                    for item in self._registry.definitions()
                    if item.name == "team_send_message"
                )
            definitions = [
                item for item in definitions if self._team.visible(item.name)
            ]
        else:
            definitions = [item for item in definitions if item.name not in TEAM_TOOLS]
        if self._task is not None and self._task.background:
            definitions = [
                item for item in definitions if item.name in self._task_background_tools
            ]
        return definitions

    def _confirm_dispatch(self, notices, inbox) -> None:
        if notices and self._runtime is not None:
            self._runtime.tasks.notices.consume(notices)
        if inbox is not None and self._team is not None:
            self._team.confirm(inbox)

    async def _request_system(self, cancel: asyncio.Event | None) -> System:
        location = {}
        if self._runtime is not None:
            location["root"] = self._runtime.session.operation_root
        environment = await _interruptible(
            asyncio.to_thread(
                gather_environment,
                self._version,
                self._provider.model,
                **location,
            ),
            cancel,
        )
        context = self._team.instructions() if self._team is not None else ""
        return await self._system_with_index(
            "\n".join(filter(None, (environment.render(), context))), cancel
        )

    async def _system_with_index(
        self, environment: str, cancel: asyncio.Event | None
    ) -> System:
        runtime = self._runtime
        index = ""
        if runtime and runtime.memory:
            index = await _interruptible(runtime.memory.request_index(), cancel)
        return System(
            build_system_prompt(
                instructions=runtime.instructions if runtime else "",
                memory=index,
                skills=mask_credentials(self._skills.catalog_text(), self._secrets)
                if self._skills
                else "",
            ),
            environment,
        )

    def _skill_system(self, system: System) -> System:
        runtime = self._runtime
        role_notes = ""
        if self._role is not None and self._role.body:
            role_notes = f"## 子 Agent 角色指令\n{mask_credentials(self._role.body, self._secrets)}"
        if self._catalog is not None:
            catalog = "## 可委派的子 Agent\n" + mask_credentials(
                self._catalog.describe(), self._secrets
            )
            role_notes = "\n\n".join(filter(None, (role_notes, catalog)))
        body = ""
        if runtime is not None and self._skills is not None:
            runtime.active_skills.refresh(self._skills.versions())
            body = mask_credentials(runtime.active_skills.render(), self._secrets)
        return System(
            system.stable,
            "\n\n".join(filter(None, (system.environment, role_notes, body))),
        )

    def _with_restore_reminder(self, standard: str) -> str:
        recent = self._runtime.restore_reminder if self._runtime else ""
        return "\n\n".join(filter(None, (standard, recent)))

    def _fit_recall(
        self,
        messages: list[Message],
        system: System,
        definitions: list[ToolDefinition],
        reminder: str,
        entries: tuple[str, ...],
    ) -> str:
        runtime = self._runtime
        if not entries or runtime is None:
            return reminder
        overhead = request_overhead_bytes(system, definitions, reminder)
        budget = remaining_message_bytes(messages, runtime.context_window) - overhead
        if runtime.anchor or runtime.anchor_len:
            # The SDK anchor already includes the previously observed overhead.
            delta = overhead - (runtime.anchor_overhead_bytes or 0)
            anchored = (
                remaining_message_bytes(
                    messages[runtime.anchor_len :],
                    runtime.context_window - runtime.anchor,
                )
                - delta
            )
            budget = min(budget, anchored)
        recall = render_recall(entries, max_bytes=budget - (2 if reminder else 0))
        return "\n\n".join(filter(None, (reminder, recall)))

    def _request_reminder(self, mode: Mode, iteration: int) -> str:
        planning = mode is Mode.PLAN
        reminders = (
            plan_reminder(
                (iteration - 1) % PLAN_REMINDER_INTERVAL == 0,
                approval_hint=self._plan_approval_hint,
            )
            if planning
            else "",
            deferred_tool_reminder(self._registry.pending_names(read_only=planning)),
        )
        return "\n\n".join(filter(None, reminders))

    async def _stream_once(
        self, request: Request, cancel: asyncio.Event | None
    ) -> AsyncGenerator[StreamEvent, None]:
        async with aclosing(self._provider.stream(request)) as events:
            while (
                event := await _interruptible(anext(events, None), cancel)
            ) is not None:
                yield event

    def _observe_usage(
        self, usage: Usage | None, convo: Conversation, overhead: int
    ) -> None:
        if self._runtime is not None and usage is not None:
            self._runtime.observe_usage(usage, convo.length(), overhead_bytes=overhead)

    async def _settle_failed_turn(
        self,
        turn: Turn,
        initial_anchor: tuple[int, int, int | None],
    ) -> None:
        if turn.staged.last_role() == ROLE_TOOL:
            await turn.finish(NOTICE_STREAM_ERR, "error")
            return
        await turn.rollback()
        if self._runtime is not None:
            (
                self._runtime.anchor,
                self._runtime.anchor_len,
                self._runtime.anchor_overhead_bytes,
            ) = initial_anchor

    async def request_overhead(
        self, mode: Mode, cancel: asyncio.Event | None = None
    ) -> int:
        system = await self._request_system(cancel)
        reminder = self._with_restore_reminder(self._request_reminder(mode, 1))
        return request_overhead_bytes(
            self._skill_system(system), self._definitions(mode), reminder
        )

    async def run_force_compact(
        self, conv: Conversation, mode: Mode, cancel: asyncio.Event | None = None
    ) -> AsyncGenerator[CompactEvent, None]:
        if self._runtime is None:
            return
        async with self._runtime.lock:
            state = self._runtime.hook_state
            scope = HookScope(parent=state.waiting)
            try:
                overhead = await self.request_overhead(mode, cancel)
                definitions = self._definitions(mode)
                async with aclosing(
                    self._manage(
                        conv,
                        definitions,
                        TriggerKind.MANUAL,
                        cancel,
                        overhead=overhead,
                        mode=mode,
                        hook_scope=scope,
                    )
                ) as updates:
                    async for update in updates:
                        yield update
            except _TurnCancelled:
                await state.cancel_tasks(scope=scope)
                yield CompactEvent(TriggerKind.MANUAL, 0, error="已取消压缩")
            else:
                await asyncio.sleep(0)
                state.waiting.pending.extend(scope.pending)
            finally:
                scope.close()

    async def _manage(
        self,
        conv: Conversation,
        definitions: list[ToolDefinition],
        trigger: TriggerKind,
        cancel: asyncio.Event | None,
        *,
        overhead: int,
        turn_id: str | None = None,
        mode: Mode = Mode.DEFAULT,
        hook_scope: HookScope | None = None,
    ) -> AsyncGenerator[CompactEvent, None]:
        runtime = self._runtime
        if runtime is None:
            return
        inputs = ManageInput(
            self._compact_provider,
            conv.messages(),
            definitions,
            runtime.session,
            runtime.replacement,
            runtime.recovery,
            runtime.tracking,
            runtime.context_window,
            runtime.anchor,
            runtime.anchor_len,
            request_overhead_bytes=overhead,
            anchor_overhead_bytes=runtime.anchor_overhead_bytes,
        )
        async with aclosing(manage_context(inputs, trigger)) as updates:
            while (
                change := await _interruptible(anext(updates, None), cancel)
            ) is not None:
                if isinstance(change, CompactEvent):
                    if not self._ancestors:
                        await self._hook(
                            HookEvent.PRE_COMPACT,
                            mode,
                            cancel,
                            scope=hook_scope,
                            trigger=trigger.value,
                        )
                    yield change
                else:
                    conv.replace_messages(change.messages)
                    if change.compacted:
                        await runtime.archive(
                            Record(
                                "compact",
                                turn_id=turn_id,
                                messages=tuple(change.messages),
                            )
                        )
                    if change.compacted or change.anchor_invalidated:
                        runtime.reset_anchor()
                    if change.event is not None:
                        if not self._ancestors:
                            try:
                                await self._hook(
                                    HookEvent.POST_COMPACT,
                                    mode,
                                    cancel,
                                    scope=hook_scope,
                                    trigger=trigger.value,
                                    before_tokens=change.before_tokens,
                                    after_tokens=change.after_tokens,
                                    outcome="success" if change.compacted else "error",
                                )
                            except _TurnCancelled:
                                if (
                                    trigger is not TriggerKind.MANUAL
                                    or not change.compacted
                                ):
                                    raise
                                # The summary is committed before the post-compaction hook.
                                await runtime.hook_state.cancel_tasks(scope=hook_scope)
                        yield change.event
                    return

    @staticmethod
    def _tool_hook_fields(call: ToolCall) -> dict:
        try:
            params = parse_arguments(call.input)
        except (TypeError, ValueError):
            params = {}
        return {"tool_name": call.name, "tool_call_id": call.id, "tool_input": params}

    async def _pre_tool_hook(
        self,
        call: ToolCall | None,
        published: set[str],
        mode: Mode,
        cancel: asyncio.Event | None,
    ) -> str | None:
        if (
            self._hooks is None
            or not self._hooks.rules[HookEvent.PRE_TOOL_USE]
            or call is None
            or call.name not in published
            or self._task_tool_error(call.name) is not None
            or self._registry.get(call.name) is None
            or self._registry.argument_error(call.name, call.input) is not None
            or (self._team is not None and self._team.refusal(call, mode) is not None)
            or (
                mode is Mode.PLAN
                and not self._registry.is_read_only(call.name)
                and (self._team is None or not self._team.plan_protocol(call))
            )
        ):
            return None
        fields = self._tool_hook_fields(call)
        params = fields["tool_input"]
        if call.name == "bash" and hits_blacklist(params["command"]):
            return None
        if call.name in ("glob", "grep"):
            name = "pattern" if call.name == "glob" else "glob"
            pattern = params.get(name, "")
            if not isinstance(pattern, str) or not search_pattern_is_relative(pattern):
                return None
        if call.name == "install_skill":
            try:
                source_origin(params["source"])
            except SkillError:
                return None
        return await self._hook(HookEvent.PRE_TOOL_USE, mode, cancel, **fields)

    def _check_permission(
        self, mode: Mode, call: ToolCall, *, published: set[str] | None = None
    ) -> tuple[Decision, str]:
        if reason := self._task_tool_error(call.name):
            return Decision.DENY, reason
        if call.name in TEAM_TOOLS and self._team is None:
            return Decision.DENY, "当前会话没有团队权限。"
        tool = self._registry.get(call.name)
        if self._team is not None:
            mode = self._team.effective_mode(mode)
            if (
                call.name in TEAM_TOOLS
                or call.name in ("agent", "bash")
                and tool is not None
            ) and (invalid := self._registry.argument_error(call.name, call.input)):
                return Decision.DENY, invalid.content
            if reason := self._team.refusal(call, mode):
                return Decision.DENY, reason
        if (
            self._catalog is not None
            and tool is not None
            and call.name in CONTROL_TOOLS
        ):
            if published is not None and call.name not in published:
                return Decision.DENY, "当前工具范围不允许此子任务操作"
            if mode is Mode.PLAN and call.name == "send_message":
                return Decision.DENY, "Plan 模式下暂停续派"
            if invalid := self._registry.argument_error(call.name, call.input):
                return Decision.DENY, invalid.content
        if tool is None and (
            self._ancestors or self._registry is not self._base_registry
        ):
            return Decision.DENY, "当前技能作用域内没有此工具"
        read_only = self._registry.is_read_only(call.name)
        plan_protocol = self._team is not None and self._team.plan_protocol(call)
        if mode is Mode.PLAN and not read_only and not plan_protocol:
            if call.name == "install_skill":
                return Decision.DENY, "计划模式禁止安装技能，请切回默认模式后重试"
            return Decision.DENY, "计划模式仅能使用只读工具"
        if self._skills and self._runtime and call.name == "load_skill":
            if invalid := self._registry.argument_error(call.name, call.input):
                return Decision.DENY, invalid.content
            return Decision.ALLOW, ""
        if (
            published is not None
            and self._registry.is_deferred(call.name)
            and call.name not in published
        ):
            return Decision.DENY, "MCP 工具尚未加载，请先调用 tool_search"
        if (
            isinstance(tool, SkillScript)
            and published is not None
            and call.name not in published
        ):
            return Decision.DENY, "专属工具将在下一次模型请求中发布"
        engine = self._permission_engine
        one_time = getattr(tool, "requires_confirmation", False) or (
            self._team is not None and self._team.confirmation(call)
        )
        if engine is None and not one_time:
            return Decision.ALLOW, ""
        if invalid := self._registry.argument_error(call.name, call.input):
            return Decision.DENY, invalid.content
        if call.name == "install_skill":
            try:
                source_origin(parse_arguments(call.input)["source"])
            except SkillError as error:
                return Decision.DENY, str(error)
        decision, reason = (
            engine.check(
                mode,
                call,
                read_only or call.name in CONTROL_TOOLS or call.name in TEAM_TOOLS,
                mcp_server=registered_server(self._registry, call.name),
                allow_unmatched=bool(
                    self._role is not None
                    and self._role.source == "user"
                    and self._role.permission_mode == "dontAsk"
                ),
            )
            if engine is not None
            else (Decision.ALLOW, "")
        )
        if one_time and decision is not Decision.DENY:
            return Decision.ASK, "此调用只允许批准当前来源或脚本版本"
        return decision, reason

    def _task_tool_error(self, name: str) -> str | None:
        if self._task is None:
            return None
        if name in CONTROL_TOOLS:
            return "子 Agent 不能再委派或管理其他子任务"
        if self._task.background and name not in self._task_background_tools:
            return "后台子 Agent 未获准使用此工具"
        return None

    def _bind_call(self, call: ToolCall) -> ToolCall | None:
        if self._permission_engine is None:
            return call
        return self._permission_engine.bind_file_call(call)

    def _approval_details(self, call: ToolCall) -> str:
        values = _mask_arguments(parse_arguments(call.input), self._secrets)
        tool = self._registry.get(call.name)
        if isinstance(tool, SkillScript):
            values["script"] = mask_credentials(str(tool.spec.script), self._secrets)
            values["sha256"] = tool.spec.digest
        return json.dumps(values, ensure_ascii=False, indent=2)

    def _allow_rule(self, call: ToolCall) -> str:
        engine = self._permission_engine
        if engine is None or mask_credentials(call.input, self._secrets) != call.input:
            return ""
        try:
            return engine.allow_rule(
                call, mcp_server=registered_server(self._registry, call.name)
            )
        except ValueError:
            return ""

    async def _persist_allow(self, call: ToolCall) -> bool:
        engine = self._permission_engine
        if engine is None or mask_credentials(call.input, self._secrets) != call.input:
            return False
        try:
            await asyncio.to_thread(
                engine.persist_local_allow,
                call,
                mcp_server=registered_server(self._registry, call.name),
            )
        except (OSError, ValueError):
            return False
        return True

    def _checkout_spill_tool(self, call: ToolCall) -> ReadFileTool | None:
        if self._runtime is None or call.name != "read_file":
            return None
        session = self._runtime.session
        if not session.checkout_id:
            return None
        raw = parse_arguments(call.input).get("path")
        if not isinstance(raw, str):
            return None
        path = session.work_dir / Path(raw)
        if path.parent != session.spill_dir:
            return None
        if path.resolve() != path or (path.is_file() and path.stat().st_nlink != 1):
            raise PermissionError("工具结果路径不是独立普通文件")
        return ReadFileTool(session.work_dir)

    async def _execute_timed(
        self,
        call: ToolCall,
        bound: ToolCall | None,
        refused: Result | None,
        mode: Mode,
    ) -> tuple[Result, int | None]:
        if refused is not None:
            return refused, None
        started_ns = perf_counter_ns()
        result = await self._execute(call, bound, None, mode)
        return result, perf_counter_ns() - started_ns

    async def _execute(
        self,
        call: ToolCall,
        bound: ToolCall | None,
        refused: Result | None,
        mode: Mode,
    ) -> Result:
        if refused is not None:
            return refused
        if (
            bound is None
            or self._bind_call(call) != bound
            or self._bind_call(bound) != bound
        ):
            return Result("已确认的文件路径发生变化", is_error=True)
        try:
            if self._team is not None and (
                bound.name in TEAM_TOOLS
                or (self._team.coordinator and bound.name == "bash")
            ):
                result = await self._team.execute(bound, mode)
                return Result(
                    mask_credentials(result.content, self._secrets), result.is_error
                )
            spill = self._checkout_spill_tool(bound)
            if spill is not None:
                result = await execute_tool(spill, bound.input)
            elif mode is Mode.PLAN and isinstance(
                self._registry.get(bound.name), ToolSearch
            ):
                result = await execute_tool(
                    ToolSearch(self._registry, read_only=True), bound.input
                )
            else:
                runtime = self._file_runtime
                tool = self._registry.get(bound.name)
                if runtime is not None and bound.name in {"write_file", "edit_file"}:
                    track = runtime.writer is not None and not runtime._archive_failed
                    history = FileHistory(
                        self._file_session or runtime.session,
                        tracked=track,
                        writer_owned=runtime.writer is not None,
                        observe_write=(
                            lambda transaction, change, before, after: (
                                self._observe_write(
                                    bound.id,
                                    (self._file_session or runtime.session).checkout_id,
                                    transaction,
                                    change,
                                    before,
                                    after,
                                )
                            )
                        )
                        if self._observe_write
                        else None,
                        note_untracked=self._note_untracked,
                    )
                    token = ACTIVE_HISTORY.set(history)
                    try:
                        async with runtime.mutation_lock:
                            result = await self._registry.execute(
                                bound.name, bound.input
                            )
                    finally:
                        ACTIVE_HISTORY.reset(token)
                    if not result.is_error and history.coverage_gap:
                        result.content += (
                            "\n本次写入超出文件备份额度，无法跨过该位置恢复文件。"
                        )
                    if (
                        not result.is_error
                        and not track
                        and runtime.rewind_notice_pending
                    ):
                        result.content += "\n当前会话存档中断，本次写入无持久回退记录。"
                        runtime.rewind_notice_pending = False
                elif self._note_untracked is not None and (
                    bound.name == "bash" or isinstance(tool, SkillScript)
                ):
                    started = (
                        SKILL_SCRIPT_STARTED
                        if isinstance(tool, SkillScript)
                        else BASH_STARTED
                    )
                    token = started.set(self._note_untracked)
                    try:
                        result = await self._registry.execute(bound.name, bound.input)
                    finally:
                        started.reset(token)
                else:
                    if (
                        self._note_untracked is not None
                        and isinstance(tool, McpTool)
                        and tool.category == "command"
                    ):
                        self._note_untracked()
                    result = await self._registry.execute(bound.name, bound.input)
        except Exception:  # noqa: BLE001
            return Result("工具执行失败", is_error=True)
        return Result(
            mask_credentials(result.content, self._secrets),
            result.is_error,
            result.exit_code,
            mask_credentials(result.file_content, self._secrets)
            if result.file_content is not None
            else None,
        )

    def _prepare_call(
        self, call: ToolCall
    ) -> tuple[str, ToolCall, Result | None, str | None]:
        try:
            values = parse_arguments(call.input)
        except (TypeError, ValueError):
            values = {}
        parameter_error = None
        file_path = None
        try:
            safe_values = _mask_arguments(values, self._secrets)
            arguments = json.dumps(safe_values, ensure_ascii=False)
            arguments.encode("utf-8")
            if call.name in {"read_file", "write_file", "edit_file"}:
                path = safe_values.get("path")
                if isinstance(path, str) and 0 < len(path) <= 4096:
                    file_path = path
            preview_parts = [
                str(safe_values[key])
                for key in ("path", "command", "pattern", "glob")
                if key in safe_values
            ]
            if call.name == "agent" and isinstance(safe_values.get("description"), str):
                preview_parts.append(safe_values["description"])
            if call.name == "read_file":
                preview_parts.extend(
                    f"{key}={safe_values[key]}"
                    for key in ("offset", "limit")
                    if type(safe_values.get(key)) is int
                )
            preview = " · ".join(preview_parts)
        except (RecursionError, UnicodeError):
            arguments = "{}"
            preview = ""
            parameter_error = Result("工具参数必须是有效的 JSON 对象", is_error=True)
        if len(preview) > 80:
            preview = preview[:79] + "…"
        name = mask_credentials(call.name, self._secrets)
        if name != call.name:
            name = "redacted_tool"
        return preview, ToolCall(call.id, name, arguments), parameter_error, file_path


def _mask_arguments(value: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(value, dict):
        return {
            mask_credentials(key, secrets): _mask_arguments(child, secrets)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [_mask_arguments(child, secrets) for child in value]
    if isinstance(value, str):
        return mask_credentials(value, secrets)
    return value


def _complete_batch(calls: list[ToolCall], reason: str | None) -> bool:
    return reason in _CALL_ENDINGS and has_valid_tool_call_identities(calls)


async def _interruptible[T](step: Awaitable[T], cancel: asyncio.Event | None) -> T:
    if cancel is None:
        return await step
    work = asyncio.ensure_future(step)
    wait = asyncio.create_task(cancel.wait())
    try:
        if cancel.is_set():
            raise _TurnCancelled
        await asyncio.wait((work, wait), return_when=asyncio.FIRST_COMPLETED)
        if cancel.is_set():
            raise _TurnCancelled
        return work.result()
    finally:
        for task in (work, wait):
            if not task.done():
                task.cancel()
        await asyncio.gather(work, wait, return_exceptions=True)
