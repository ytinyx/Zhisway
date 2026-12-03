import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable
from contextlib import aclosing, nullcontext
from itertools import groupby
from typing import Any

from .. import __version__
from ..compact.compact import CompactEvent, ManageInput, TriggerKind, manage_context
from ..compact.const import MANUAL_SAFETY_MARGIN
from ..compact.token import remaining_message_bytes, request_overhead_bytes
from ..conversation import Conversation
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
    mask_credentials,
)
from ..mcp.search import ToolSearch
from ..mcp.tool import registered_server
from ..memory import render_recall
from ..permission import Decision, Mode, Outcome
from ..permission.engine import Engine
from ..prompt import build_system_prompt
from ..prompt.environment import gather_environment
from ..prompt.reminder import deferred_tool_reminder, plan_reminder
from ..session import Origin, Record
from ..session import Outcome as TurnOutcome
from ..session.rewind import checkpoint_record
from ..skills import Skill, SkillError
from ..skills.service import SkillService
from ..tool import Registry, Result, parse_arguments
from ..tool.file_history import ACTIVE_HISTORY, FileHistory
from ..tool.registry import execute_tool
from ..tool.skill_script import SkillScript
from .event import ApprovalRequest, Event, Phase, ToolEvent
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
        secrets: tuple[str, ...] = (),
        permission_engine: Engine | None = None,
        runtime: SessionRuntime | None = None,
        skills: SkillService | None = None,
    ) -> None:
        self._provider = provider
        self._base_registry = registry
        self._registry = registry
        self._secrets = secrets
        self._version = version
        self._permission_engine = permission_engine
        self._runtime = runtime
        self._skills = skills

    async def run(
        self,
        conv: Conversation,
        question: str,
        mode: Mode = Mode.NORMAL,
        cancel: asyncio.Event | None = None,
        *,
        origin: Origin = "user",
        skill: Skill | None = None,
    ) -> AsyncGenerator[Event, None]:
        guard = self._runtime.lock if self._runtime is not None else nullcontext()
        async with (
            guard,
            aclosing(self._run(conv, question, mode, cancel, origin)) as events,
        ):
            if self._runtime and self._skills:
                self._registry = self._base_registry
                active = self._runtime.active_skills
                active.begin_turn()
                active.refresh(self._skills.versions())
                if skill is not None:
                    active.activate(skill, question)
            async for event in events:
                if self._runtime and self._runtime.archive_notice:
                    notice, self._runtime.archive_notice = (
                        self._runtime.archive_notice,
                        "",
                    )
                    yield Event(notice=notice)
                yield event

    async def _run(
        self,
        conv: Conversation,
        question: str,
        mode: Mode,
        cancel: asyncio.Event | None,
        origin: Origin,
    ) -> AsyncGenerator[Event, None]:
        runtime = self._runtime
        turn = Turn(conv, runtime, self._provider, question, origin)
        if runtime is not None and runtime.writer is not None:
            try:
                runtime.file_head = await asyncio.to_thread(
                    FileHistory(runtime.session).head
                )
            except (OSError, RuntimeError, ValueError):
                runtime.file_head = "f" * 32
            await runtime.archive(checkpoint_record(question, runtime.file_head))
        staged = turn.staged
        await turn.append(Message("user", question))
        initial_anchor = (
            (runtime.anchor, runtime.anchor_len, runtime.anchor_overhead_bytes)
            if runtime
            else (0, 0, None)
        )
        try:
            entries = ()
            if runtime and runtime.memory and turn.real_user:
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
            yield Event(notice=NOTICE_CANCELLED, done=True)
            return
        unknown_run = 0

        for iteration in range(1, MAX_ITERATIONS + 1):
            yield Event(iter=iteration)
            self._refresh_tool_scope()
            definitions = self._definitions(mode)
            published = {definition.name for definition in definitions}
            standard = self._request_reminder(mode, iteration)
            reminder = self._with_restore_reminder(standard)
            try:
                if iteration > 1 and runtime and (runtime.memory or self._skills):
                    system = await self._system_with_index(system.environment, cancel)
                scoped_system = self._skill_system(system)
                overhead = request_overhead_bytes(scoped_system, definitions, reminder)
                async with aclosing(
                    self._manage(
                        staged,
                        definitions,
                        TriggerKind.AUTO,
                        cancel,
                        overhead=overhead,
                        turn_id=turn.id,
                    )
                ) as updates:
                    async for update in updates:
                        yield Event(compact=update)
                for attempt in range(2):
                    if cancel is not None and cancel.is_set():
                        raise _TurnCancelled
                    messages = staged.messages()
                    reminder = self._with_restore_reminder(standard)
                    reminder = self._fit_recall(
                        messages, scoped_system, definitions, reminder, entries
                    )
                    overhead = request_overhead_bytes(
                        scoped_system, definitions, reminder
                    )
                    request = Request(messages, definitions, scoped_system, reminder)
                    if runtime:
                        runtime.restore_reminder = ""
                    pieces: list[str] = []
                    calls: list[ToolCall] = []
                    terminal: StreamEvent | None = None
                    usage = None
                    async with aclosing(self._stream_once(request, cancel)) as events:
                        async for event in events:
                            if event.text:
                                pieces.append(event.text)
                                yield Event(text=event.text)
                            calls.extend(event.tool_calls)
                            if event.usage is not None:
                                usage = event.usage
                                yield Event(usage=usage)
                            if event.err is not None or event.done:
                                terminal = event
                                break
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
                            overhead=request_overhead_bytes(
                                system, definitions, standard
                            ),
                            turn_id=turn.id,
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
                yield Event(notice=NOTICE_CANCELLED, done=True)
                return
            except Exception:  # noqa: BLE001
                terminal = StreamEvent(err=ProviderError("request"))

            if terminal is None or terminal.err is not None:
                error = terminal.err if terminal is not None else None
                await self._settle_failed_turn(turn, initial_anchor)
                yield Event(
                    err=error
                    if isinstance(error, ProviderError)
                    else ProviderError("request")
                )
                return
            text = "".join(pieces)
            if not calls:
                if terminal.finish_reason in ("tool_calls", "tool_use"):
                    await self._settle_failed_turn(turn, initial_anchor)
                    yield Event(err=ProviderError("protocol"))
                    return
                outcome: TurnOutcome = (
                    "success"
                    if terminal.finish_reason in ("stop", "end_turn", "stop_sequence")
                    else "truncated"
                )
                if not text.strip():
                    if outcome == "success":
                        outcome = "empty"
                    text = (
                        "本轮工具已执行，可以继续提问"
                        if staged.last_role() == ROLE_TOOL
                        else "模型未返回正文"
                    )
                    yield Event(text=text)
                await turn.finish(text, outcome)
                self._observe_usage(usage, conv, overhead)
                yield Event(done=True)
                return

            if (
                terminal.tool_batch_complete is False
                or not _complete_batch(calls, terminal.finish_reason)
                or (runtime is not None and not runtime.reserve_tool_ids(calls))
            ):
                await self._settle_failed_turn(turn, initial_anchor)
                yield Event(err=ProviderError("protocol"))
                return

            prepared = [self._prepare_call(call) for call in calls]
            await turn.append(
                Message("assistant", text, tool_calls=[item[1] for item in prepared])
            )
            self._observe_usage(usage, staged, overhead)
            positions = list(range(len(calls)))
            results: list[ToolResult] = []
            for read_only, indices in groupby(
                positions,
                key=lambda index: (
                    self._registry.is_read_only(calls[index].name)
                    and calls[index].name != "load_skill"
                ),
            ):
                ordered = list(indices)
                batches = [ordered] if read_only else ([index] for index in ordered)
                for batch in batches:
                    if cancel is not None and cancel.is_set():
                        break
                    descriptions = [
                        (
                            mask_credentials(calls[index].name, self._secrets),
                            prepared[index][0],
                        )
                        for index in batch
                    ]
                    for name, args in descriptions:
                        yield Event(tool=ToolEvent(Phase.START, name, args))
                    refused: dict[int, Result] = {}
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
                        decision, reason = self._check_permission(
                            mode, bound or call, published=published
                        )
                        if bound is None:
                            reason = reason or "无法验证文件路径"
                            decision = Decision.DENY
                        if decision is Decision.DENY:
                            refused[index] = Result(
                                mask_credentials(reason, self._secrets), is_error=True
                            )
                        elif decision is Decision.ASK:
                            tool = self._registry.get(call.name)
                            one_time = getattr(tool, "requires_confirmation", False)
                            respond = asyncio.get_running_loop().create_future()
                            yield Event(
                                approval=ApprovalRequest(
                                    name,
                                    args,
                                    mask_credentials(reason, self._secrets),
                                    respond,
                                    self._approval_details(bound or call),
                                    allow_forever=not one_time,
                                )
                            )
                            try:
                                outcome = await _interruptible(respond, cancel)
                            except _TurnCancelled:
                                break
                            if outcome is Outcome.DENY_ONCE:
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
                    if cancel is not None and cancel.is_set():
                        batch_results = [
                            Result(NOTICE_CANCELLED, is_error=True) for _ in batch
                        ]
                    else:
                        tasks = [
                            asyncio.create_task(
                                self._execute(
                                    calls[index],
                                    executable[index],
                                    refused.get(index),
                                    mode,
                                    question,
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
                            Result(NOTICE_CANCELLED, is_error=True)
                            if task.cancelled()
                            else task.result()
                            for task in tasks
                        ]
                    for index, result, (name, args) in zip(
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
                        yield Event(tool=ToolEvent(Phase.END, name, args, result))
                if cancel is not None and cancel.is_set():
                    break

            results.extend(
                ToolResult(call.id, NOTICE_CANCELLED, is_error=True)
                for call in calls[len(results) :]
            )
            await turn.append(Message(ROLE_TOOL, tool_results=results))
            if cancel is not None and cancel.is_set():
                await turn.finish(NOTICE_CANCELLED, "cancelled")
                yield Event(notice=NOTICE_CANCELLED, done=True)
                return

            if all(self._registry.get(call.name) is None for call in calls):
                unknown_run += 1
            else:
                unknown_run = 0
            if unknown_run >= MAX_UNKNOWN_RUN:
                await turn.finish(NOTICE_UNKNOWN_TOOLS, "limit")
                yield Event(notice=NOTICE_UNKNOWN_TOOLS, done=True)
                return

        await turn.finish(NOTICE_MAX_ITER, "limit")
        yield Event(notice=NOTICE_MAX_ITER, done=True)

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
        self._registry = self._base_registry.scoped(
            active.allowed, tools, active=self._registry.active_names()
        )

    def _definitions(self, mode: Mode) -> list[ToolDefinition]:
        if mode is Mode.PLAN:
            return self._registry.read_only_definitions()
        return self._registry.definitions()

    async def _request_system(self, cancel: asyncio.Event | None) -> System:
        environment = await _interruptible(
            asyncio.to_thread(gather_environment, self._version, self._provider.model),
            cancel,
        )
        return await self._system_with_index(environment.render(), cancel)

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
        if not runtime or not self._skills:
            return system
        runtime.active_skills.refresh(self._skills.versions())
        body = mask_credentials(runtime.active_skills.render(), self._secrets)
        return System(
            system.stable, "\n\n".join(filter(None, (system.environment, body)))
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
            plan_reminder((iteration - 1) % PLAN_REMINDER_INTERVAL == 0)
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
            try:
                overhead = await self.request_overhead(mode, cancel)
                definitions = self._definitions(mode)
                async with aclosing(
                    self._manage(
                        conv, definitions, TriggerKind.MANUAL, cancel, overhead=overhead
                    )
                ) as updates:
                    async for update in updates:
                        yield update
            except _TurnCancelled:
                yield CompactEvent(TriggerKind.MANUAL, 0, error="已取消压缩")

    async def _manage(
        self,
        conv: Conversation,
        definitions: list[ToolDefinition],
        trigger: TriggerKind,
        cancel: asyncio.Event | None,
        *,
        overhead: int,
        turn_id: str | None = None,
    ) -> AsyncGenerator[CompactEvent, None]:
        runtime = self._runtime
        if runtime is None:
            return
        inputs = ManageInput(
            self._provider,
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
                        yield change.event
                    return

    def _check_permission(
        self, mode: Mode, call: ToolCall, *, published: set[str] | None = None
    ) -> tuple[Decision, str]:
        tool = self._registry.get(call.name)
        if tool is None and self._registry is not self._base_registry:
            return Decision.DENY, "当前技能作用域内没有此工具"
        read_only = self._registry.is_read_only(call.name)
        if mode is Mode.PLAN and not read_only:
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
        engine = self._permission_engine
        one_time = getattr(tool, "requires_confirmation", False)
        if engine is None and not one_time:
            return Decision.ALLOW, ""
        if invalid := self._registry.argument_error(call.name, call.input):
            return Decision.DENY, invalid.content
        decision, reason = (
            engine.check(
                mode,
                call,
                read_only,
                mcp_server=registered_server(self._registry, call.name),
            )
            if engine is not None
            else (Decision.ALLOW, "")
        )
        if one_time and decision is not Decision.DENY:
            return Decision.ASK, "此调用只允许批准当前来源或脚本版本"
        return decision, reason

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

    async def _execute(
        self,
        call: ToolCall,
        bound: ToolCall | None,
        refused: Result | None,
        mode: Mode,
        question: str = "",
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
            if bound.name == "load_skill" and self._skills and self._runtime:
                name = parse_arguments(bound.input)["name"]
                try:
                    skill = self._skills.skill(name)
                    if skill.mode == "fork":
                        raise SkillError("当前技能需要隔离执行。")
                    self._runtime.active_skills.activate(skill, skill.render(question))
                    return Result(f"已激活技能 {skill.name}。")
                except SkillError as error:
                    return Result(
                        mask_credentials(str(error), self._secrets), is_error=True
                    )
            if mode is Mode.PLAN and isinstance(
                self._registry.get(bound.name), ToolSearch
            ):
                result = await execute_tool(
                    ToolSearch(self._registry, read_only=True), bound.input
                )
            else:
                runtime = self._runtime
                if runtime is not None and bound.name in {"write_file", "edit_file"}:
                    track = runtime.writer is not None and not runtime._archive_failed
                    history = FileHistory(
                        runtime.session,
                        tracked=track,
                        writer_owned=runtime.writer is not None,
                    )
                    token = ACTIVE_HISTORY.set(history)
                    try:
                        result = await self._registry.execute(bound.name, bound.input)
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
                else:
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

    def _prepare_call(self, call: ToolCall) -> tuple[str, ToolCall, Result | None]:
        try:
            values = parse_arguments(call.input)
        except (TypeError, ValueError):
            values = {}
        parameter_error = None
        try:
            safe_values = _mask_arguments(values, self._secrets)
            arguments = json.dumps(safe_values, ensure_ascii=False)
            arguments.encode("utf-8")
            preview_parts = [
                str(safe_values[key])
                for key in ("path", "command", "pattern", "glob")
                if key in safe_values
            ]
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
        return preview, ToolCall(call.id, name, arguments), parameter_error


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
    return (
        reason in _CALL_ENDINGS
        and all(
            isinstance(call.id, str)
            and call.id.strip()
            and isinstance(call.name, str)
            and call.name.strip()
            for call in calls
        )
        and len({call.id for call in calls}) == len(calls)
    )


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
