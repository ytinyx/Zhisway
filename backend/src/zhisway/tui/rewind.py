from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, cast

from ..command import CommandError, CommandUsage
from ..compact.state import (
    AutoCompactTrackingState,
    ContentReplacementState,
    RecoveryState,
)
from ..compact.summary_prompt import SummaryMessage
from ..conversation import Conversation
from ..llm import ToolCall, mask_credentials
from ..permission import Decision, Mode
from ..permission.settings import SettingsError
from ..session import LoadedSession, load_session
from ..session.rewind import RewindMode, rewind_record
from ..session.writer import Record
from ..tool.file_history import FileHistory, FilePlan, HistoryError
from .dialogs import ConfirmAction

if TYPE_CHECKING:
    from ..agent.runtime import SessionRuntime
    from .app import ZhiswayApp


class RewindCommands:
    def __init__(self, app: ZhiswayApp, output: Callable[[str], None]) -> None:
        self.app = app
        self.output = output

    async def run(self, args: str) -> None:
        app = self.app
        runtime = app._runtime
        if runtime is None or runtime.writer is None:
            raise CommandError("当前没有可回退的会话存档。")
        if runtime._archive_failed and args.casefold() != "retry":
            raise CommandError("当前会话存档中断，无法从这份历史回退。")
        history = FileHistory(runtime.session)
        if not args:
            archive = await asyncio.to_thread(load_session, runtime.session)
            lines = [
                f"{item.identifier}  {datetime.fromtimestamp(item.timestamp):%m-%d %H:%M}  {item.label}  "
                f"{'可回退对话' if item.conversation_available else '旧对话分支'}"
                for item in archive.checkpoints
            ]
            if history.pending.exists() or history.pointer.exists():
                lines.append("存在待结算的文件事务。输入 /rewind retry 重试。")
            self.output("\n".join(lines) or "当前会话没有检查点。")
            return
        if args.casefold() == "retry":
            try:
                await runtime.tasks.cancel_where(lambda task: not task.readonly)
                await asyncio.to_thread(history.settle)
            except HistoryError as error:
                raise CommandError(str(error)) from error
            app._tools.invalidate_file_reads()
            runtime.recovery = RecoveryState()
            runtime.reset_anchor()
            if not runtime._archive_failed:
                loaded = await asyncio.to_thread(load_session, runtime.session)
                if loaded.conversation_rewinds - runtime.applied_rewinds:
                    self._reconcile(runtime, loaded)
                else:
                    runtime.applied_rewinds.update(loaded.committed_rewinds)
            runtime.rewind_pending = False
            self.output("文件回退事务已结算。")
            return
        if history.pending.exists():
            raise CommandError("请先用 /rewind retry 结算待处理事务。")
        parts = args.split()
        if len(parts) > 2:
            raise CommandUsage
        mode = parts[1].casefold() if len(parts) == 2 else "both"
        mode = {"1": "both", "2": "conversation", "3": "files"}.get(mode, mode)
        if mode not in {"files", "conversation", "both"}:
            raise CommandUsage
        archive = await asyncio.to_thread(load_session, runtime.session)
        checkpoint = next(
            (item for item in archive.checkpoints if item.identifier == parts[0]), None
        )
        if checkpoint is None:
            raise CommandError("找不到可选检查点，输入 /rewind 查看列表。")
        if mode != "files" and not checkpoint.conversation_available:
            raise CommandError("该检查点已不在当前对话分支。")

        plan = None
        asks = ()
        if mode != "conversation":
            try:
                await runtime.tasks.cancel_where(lambda task: not task.readonly)
                plan = await asyncio.to_thread(
                    history.preview_checkpoint, checkpoint.file_head
                )
                asks = self._check_permission(plan)
            except HistoryError as error:
                raise CommandError(str(error)) from error
        record = rewind_record(checkpoint.identifier, cast(RewindMode, mode))
        labels = {"files": "仅文件", "conversation": "仅对话", "both": "文件与对话"}
        lines = [
            f"回退到 {checkpoint.identifier}（{labels[mode]}）？",
            checkpoint.label,
        ]
        if mode != "files":
            projected = await asyncio.to_thread(
                load_session, runtime.session, projected_rewind=record
            )
            lines.append(
                f"对话消息 {len(archive.messages)} → {len(projected.messages)}"
            )
        if plan is not None:
            lines.append(f"文件 {len(plan.changes)} 个")
            lines.extend(
                f"{'移除' if change.after is None else '恢复'}  {change.path}"
                + ("（需本次授权）" if change.path in asks else "")
                for change in plan.changes
            )
            if not plan.changes:
                lines.append("没有受管文件需要恢复。")

        async def confirm(accepted: bool) -> None:
            if not accepted:
                self.output("已取消回退。")
                return
            if runtime is not app._runtime or not app._command_ui.idle:
                self.output("会话状态已变化，请重新选择检查点。")
                return
            task = asyncio.create_task(
                self._commit(runtime, history, record, plan, asks)
            )
            app._maintenance_task = task
            try:
                await asyncio.shield(task)
            finally:
                if task.done() and app._maintenance_task is task:
                    app._maintenance_task = None

        app.push_screen(
            ConfirmAction(mask_credentials("\n".join(lines), app._secrets)), confirm
        )

    def _check_permission(self, plan: FilePlan) -> tuple[str, ...]:
        app = self.app
        if app.mode is Mode.PLAN:
            raise HistoryError("计划模式下只能选择对话回退。")
        engine = app._permission_engine
        if engine is None:
            return (
                tuple(change.path for change in plan.changes)
                if app.mode is Mode.DEFAULT
                else ()
            )
        try:
            engine = engine.refreshed()
        except (OSError, SettingsError) as error:
            raise HistoryError("无法读取当前权限规则，请检查配置后重试。") from error
        ask = set()
        for change in plan.changes:
            arguments = json.dumps({"path": change.path}, ensure_ascii=False)
            for name in ("write_file", "edit_file"):
                decision, reason = engine.check(
                    app.mode, ToolCall("rewind", name, arguments)
                )
                if decision is Decision.DENY:
                    raise HistoryError(f"无法回退 {change.path}（{reason}）")
                if decision is Decision.ASK:
                    ask.add(change.path)
        return tuple(sorted(ask))

    def _reconcile(self, runtime: SessionRuntime, loaded: LoadedSession) -> None:
        app = self.app
        runtime.tracking = AutoCompactTrackingState()
        runtime.replacement = ContentReplacementState()
        runtime.restore_state(loaded)
        app.conv = Conversation.from_messages(loaded.messages)
        app._usage = loaded.usage
        app._usage_incomplete = loaded.usage_incomplete
        app._refresh_status()
        app._replay_history()

    async def _commit(
        self,
        runtime: SessionRuntime,
        history: FileHistory,
        record: Record,
        plan: FilePlan | None,
        asks: tuple[str, ...],
    ) -> None:
        from .app import SessionState

        app = self.app
        writer = runtime.writer
        if writer is None:
            self.output("当前会话无法写入回退边界。")
            return
        app.state = SessionState.MAINTENANCE
        try:
            if plan is not None:
                await runtime.tasks.cancel_where(lambda task: not task.readonly)
                current_asks = self._check_permission(plan)
                if any(path not in asks for path in current_asks):
                    raise HistoryError("权限规则已改变，请重新预览并确认。")
                current_plan = await asyncio.to_thread(history.preview, plan.target)
                if current_plan != plan:
                    raise HistoryError("文件状态已变化，请重新预览并确认。")
            if record.rewind_mode != "files":
                projected = await asyncio.to_thread(
                    load_session, runtime.session, projected_rewind=record
                )
                if record.transaction_id not in projected.committed_rewinds:
                    raise HistoryError("检查点已失效，请重新预览。")
                surviving = {turn.turn_id for turn in projected.successful_turns}
                await runtime.scheduler.discard_turns(runtime, surviving)
            if plan is None:
                runtime.rewind_pending = True
                await writer.append_async(record)
            else:
                runtime.rewind_pending = True
                await asyncio.to_thread(
                    history.rewind,
                    plan,
                    record.transaction_id,
                    lambda: writer.append(record),
                )
            loaded = await asyncio.to_thread(load_session, runtime.session)
            if record.transaction_id not in loaded.committed_rewinds:
                raise HistoryError("未能验证存档中的回退提交。")
            runtime.recovery = RecoveryState()
            runtime.reset_anchor()
            app._tools.invalidate_file_reads()
            if record.rewind_mode != "files":
                await runtime.tasks.discard_turns(loaded.turn_ids)
                self._reconcile(runtime, loaded)
            else:
                runtime.applied_rewinds.update(loaded.committed_rewinds)
                messages = app.conv.messages()
                if messages and isinstance(messages[0], SummaryMessage):
                    summary = messages[0]
                    if summary.summary_end is not None:
                        messages[0] = replace(
                            summary, content=summary.content[: summary.summary_end]
                        )
                        app.conv.replace_messages(messages)
            runtime.rewind_pending = False
            self.output(f"已回退到检查点 {record.checkpoint_id}。")
        except HistoryError as error:
            self.output(str(error))
        except (OSError, RuntimeError, ValueError):
            self.output("回退未能完成，请检查会话存档或使用 /rewind retry。")
        finally:
            app.state = SessionState.IDLE
