import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from time import monotonic

from ..application.session import SharedSession
from ..application.workspace import Workspace, worktree_permission
from ..compact.state import RecoveryState, SessionContext
from ..compact.summary_prompt import SummaryMessage
from ..llm import ToolCall
from ..permission import Decision, Mode
from ..permission.engine import Engine, new_engine
from ..session import LoadedSession, load_session
from ..session.presentation import SessionPresentation, presentation_lock
from ..session.rewind import Checkpoint, rewind_record
from ..session.writer import SessionWriter
from ..tool.file_history import FileHistory, FilePlan, HistoryError
from ..worktree.models import WorktreeError
from ..worktree.session import Selection


@dataclass
class FileRewindError(Exception):
    status: int
    code: str
    message: str


def saved_checkpoints(context: SessionContext) -> LoadedSession:
    if SessionPresentation.load(context).archived:
        raise FileRewindError(409, "archived", "请先取消归档再回退文件。")
    try:
        return load_session(context)
    except FileNotFoundError:
        raise FileRewindError(409, "unsaved", "该会话还没有可回退的存档。") from None


@dataclass(frozen=True)
class FileRewindPreview:
    session: tuple[str, str]
    checkpoint: Checkpoint
    mode: Mode
    context: SessionContext
    plan: FilePlan
    asks: frozenset[str]
    expires_at: float

    def matches(self, session: tuple[str, str], mode: Mode) -> bool:
        return (
            monotonic() < self.expires_at
            and self.session == session
            and self.mode is mode
        )


@dataclass
class FileRewindScope:
    history: FileHistory
    archive: LoadedSession
    writer: SessionWriter
    permissions: Engine

    def checkpoint(self, identifier: str) -> Checkpoint:
        for item in self.archive.checkpoints:
            if item.identifier == identifier:
                return item
        raise FileRewindError(404, "checkpoint", "该会话没有所选检查点。")

    async def plan(
        self, checkpoint: Checkpoint, mode: Mode
    ) -> tuple[FilePlan, frozenset[str]]:
        if self.history.pending.exists() or self.history.pointer.exists():
            raise FileRewindError(
                409, "file_rewind_pending", "工作区还有待结算的文件事务。"
            )
        plan = await asyncio.to_thread(
            self.history.preview_checkpoint, checkpoint.file_head
        )
        try:
            permissions = self.permissions.refreshed()
        except (OSError, ValueError):
            raise FileRewindError(
                403, "permissions", "无法读取当前文件权限规则。"
            ) from None
        asks = set()
        for change in plan.changes:
            arguments = json.dumps({"path": change.path}, ensure_ascii=False)
            for tool in ("write_file", "edit_file"):
                decision, _ = permissions.check(
                    mode, ToolCall("rewind", tool, arguments)
                )
                if decision is Decision.DENY:
                    raise FileRewindError(
                        403, "permissions", "当前权限规则禁止回退部分文件。"
                    )
                if decision is Decision.ASK:
                    asks.add(change.path)
        return plan, frozenset(asks)

    async def commit(
        self, preview: FileRewindPreview, current: SharedSession | None
    ) -> None:
        record = rewind_record(preview.checkpoint.identifier, "files")
        runtime = current.runtime if current else None
        if runtime:
            runtime.rewind_pending = True
        await asyncio.to_thread(
            self.history.rewind,
            preview.plan,
            record.transaction_id,
            lambda: self.writer.append(record),
        )
        loaded = await asyncio.to_thread(load_session, self.history.session)
        if record.transaction_id not in loaded.committed_rewinds:
            raise FileRewindError(409, "file_rewind", "无法验证已写入的文件回退记录。")
        if current and runtime:
            current.registry.invalidate_file_reads()
            runtime.recovery = RecoveryState()
            runtime.reset_anchor()
            runtime.applied_rewinds.update(loaded.committed_rewinds)
            runtime.rewind_pending = False
            messages = current.conversation.messages()
            if (
                messages
                and isinstance(summary := messages[0], SummaryMessage)
                and summary.summary_end is not None
            ):
                messages[0] = replace(
                    summary, content=summary.content[: summary.summary_end]
                )
                current.conversation.replace_messages(messages)


@asynccontextmanager
async def file_rewind_scope(
    workspace: Workspace,
    context: SessionContext,
    current: SharedSession | None,
    peer: SharedSession | None,
    secrets: tuple[str, ...],
) -> AsyncIterator[FileRewindScope]:
    async with AsyncExitStack() as stack:
        lock = presentation_lock(context)
        if lock is None:
            raise FileRewindError(409, "busy", "该会话正在进行其他操作。")
        stack.callback(lock.close)
        archive = await asyncio.to_thread(saved_checkpoints, context)
        if current:
            writer = current.runtime.writer
            if writer is None or not current.runtime.saved:
                raise FileRewindError(409, "unsaved", "该会话有未保存内容。")
        else:
            writer = SessionWriter.open(context, existing_only=True, secrets=secrets)
            if writer is None:
                raise FileRewindError(409, "busy", "其他进程正在使用此会话。")
            stack.push_async_callback(writer.aclose)
            archive = await asyncio.to_thread(saved_checkpoints, context)

        selection = Selection.load(context)
        permissions = current.permissions if current else new_engine(workspace.root)
        if current:
            operation = current.runtime.session
            if selection is None:
                if operation.checkout_id:
                    raise WorktreeError("会话工作树已变化。")
            elif (
                current.manager is None
                or current.tree is None
                or current.tree.id != selection.tree_id
                or operation.operation_root != current.tree.path
                or str(current.tree.path) != selection.path
                or str(current.manager.common) != selection.git_common
            ):
                raise WorktreeError("会话工作树已变化。")
            else:
                await current.manager.validate(current.tree)
        elif selection:
            manager = peer.manager if peer else None
            owns_manager = manager is None
            if manager is None:
                manager = await workspace.manager()
                stack.push_async_callback(manager.close)
            tree = await selection.acquire(manager, exclusive=owns_manager)
            stack.push_async_callback(manager.release, tree.name)
            operation = context.in_checkout(tree.path, tree.id)
            permissions = await worktree_permission(
                permissions, tree.path, workspace.root
            )
        else:
            operation = context
        yield FileRewindScope(FileHistory(operation), archive, writer, permissions)


def history_error(error: HistoryError) -> FileRewindError:
    # FileHistory's terminal diagnostics may include internal backup locations.
    detail = str(error)
    if "外部" in detail:
        message = "检测到外部文件修改或版本冲突，请查看当前文件后重新预览。"
    elif "工作树" in detail:
        message = "该检查点属于其他工作树。"
    elif "备份" in detail or "缺口" in detail:
        message = "备份缺失或记录不完整，无法安全恢复这些文件。"
    else:
        message = "当前文件状态无法安全回退，请重新选择检查点。"
    return FileRewindError(409, "file_rewind", message)
