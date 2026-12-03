from __future__ import annotations

import asyncio
import shutil
from collections.abc import Awaitable, Callable
from pathlib import Path

from ..compact.state import SessionContext, session_path
from ..session.manage import remove_session
from ..storage import atomic_write_text
from ..subagent.tasks import MAX_RUNNING
from ..worktree.manager import Manager, git
from ..worktree.models import Worktree, WorktreeError
from . import approvals
from .backend import InProcess
from .mailbox import Mailbox
from .models import Member, Team, TeamError, identifier, slug
from .persistence import TeamStore, safe_path

Round = Callable[[Team, Member], Awaitable[str]]


class TeamManager:
    def __init__(
        self, worktrees: Manager, notify: Callable[[], None] | None = None
    ) -> None:
        self.worktrees = worktrees
        self.store = TeamStore(worktrees.root, str(worktrees.common))
        self.backend = InProcess()
        self.team: Team | None = None
        self.notify = notify or (lambda: None)
        self.other_running: Callable[[], int] = lambda: 0
        self.runner: Round | None = None
        self._gate = asyncio.Lock()
        self._holds: set[str] = set()
        self._attempts: dict[str, set[str]] = {}
        self._draining = False

    @staticmethod
    def _id(member: Member) -> str:
        return member.id

    def mailbox(self, team: Team) -> Mailbox:
        return Mailbox(self.store.path(team.slug).parent)

    def _active(self, team: Team) -> None:
        if team is not self.team or team.status != "active" or self._draining:
            raise TeamError("团队当前未连接到 Lead 会话。")

    async def create(self, lead: SessionContext, name: str) -> Team:
        async with self._gate:
            if self.team is not None:
                raise TeamError("当前会话已绑定团队。")
            target = (
                await git(lead.operation_root, "symbolic-ref", "--quiet", "HEAD")
            ).strip()
            self.team = self.store.create(name, lead.session_id, lead.work_dir, target)
            return self.team

    async def attach(self, lead: SessionContext, name: str) -> Team:
        async with self._gate:
            if self.team is not None:
                raise TeamError("当前会话已绑定团队。")
            team = self.store.get(name)
            if (
                team.lead_session != lead.session_id
                or Path(team.archive_root) != lead.work_dir
            ):
                raise TeamError("请先恢复创建团队的 Lead 会话。")
            if team.status in ("closing", "cleanup_pending"):
                raise TeamError("团队正在关闭或等待清理。")
            acquired = []
            try:
                for member in team.members.values():
                    if member.status == "retired":
                        continue
                    await self._hold(team, member)
                    acquired.append(member)
                    if member.status in ("running", "starting"):
                        member.status = "interrupted"
                team.status = "active"
                self.store.save(team)
            except BaseException:
                for member in acquired:
                    await self._release(member)
                raise
            self.team = team
            self.flush(team)
            return team

    async def _hold(self, team: Team, member: Member) -> None:
        await self.worktrees.acquire(
            member.tree_name,
            exclusive=True,
            expected_id=member.tree_id,
            team_owner=team.id,
        )
        self._holds.add(member.id)

    async def _release(self, member: Member) -> None:
        if member.id in self._holds:
            await self.worktrees.release(member.tree_name)
            self._holds.remove(member.id)

    async def add(
        self,
        team: Team,
        name: str,
        role: str,
        *,
        plan_required: bool = False,
        fingerprint: str = "",
        model: str = "inherit",
        source: Path | None = None,
    ) -> Member:
        async with self._gate:
            self._active(team)
            label = slug(name, 24)
            if label == "lead" or label in team.members:
                raise TeamError("该成员名称已使用。")
            tree = await self.worktrees.create(
                f"team-{team.slug}/{label}",
                source or self.worktrees.root,
                manual=False,
                reuse=False,
                team_owner=team.id,
            )
            archive = SessionContext.create(Path(team.archive_root))
            member = Member(
                identifier(),
                label,
                role,
                archive.session_id,
                tree.name,
                tree.id,
                str(tree.path),
                tree.branch,
                fingerprint,
                model,
                plan_required=plan_required,
            )
            try:
                marker = session_path(
                    archive.work_dir, archive.session_id, "team-member"
                )
                atomic_write_text(marker, f"{team.id}:{member.id}")
                await self._hold(team, member)
                team.members[label] = member
                self.store.save(team)
            except BaseException:
                team.members.pop(label, None)
                try:
                    outcome = await self.worktrees.remove(
                        tree.name,
                        own_hold=member.id in self._holds,
                        team_owner=team.id,
                        expected_id=tree.id,
                    )
                    if outcome.directory_removed:
                        self._holds.discard(member.id)
                    if outcome.removed:
                        await asyncio.to_thread(
                            remove_session, archive, team_owner=f"{team.id}:{member.id}"
                        )
                except (WorktreeError, OSError, ValueError):
                    await self._release(member)
                raise
            return member

    def context(self, team: Team, member: Member) -> SessionContext:
        session = SessionContext.open(Path(team.archive_root), member.session_id)
        path = session_path(session.work_dir, session.session_id, "team-member")
        if path.read_text(encoding="ascii") != f"{team.id}:{member.id}":
            raise TeamError("团队成员档案身份不匹配。")
        return session.in_checkout(Path(member.path), member.tree_id)

    @staticmethod
    def resolve(team: Team, address: str, *, retired: bool = False) -> Member:
        candidate = next(
            (
                m
                for m in team.members.values()
                if address in (m.id, m.name) and (retired or m.status != "retired")
            ),
            None,
        )
        if candidate is None:
            raise TeamError("找不到同队成员。")
        return candidate

    def _sender(self, team: Team, actor: str) -> None:
        self._active(team)
        if actor != "lead" and self.resolve(team, actor).id != actor:
            raise TeamError("无效的团队发件人。")

    def _record(
        self,
        team: Team,
        sender: str,
        receiver: str,
        kind: str,
        summary: str,
        content: str,
        *,
        payload: dict | None = None,
        uid: str | None = None,
    ) -> str:
        uid = uid or identifier()
        team.outbox.append(
            {
                "sender": sender,
                "recipient": receiver,
                "kind": kind,
                "summary": summary,
                "content": content,
                "payload": payload or {},
                "message_id": uid,
            }
        )
        return uid

    def flush(self, team: Team) -> None:
        box = self.mailbox(team)
        if not team.outbox:
            return
        while team.outbox:
            entry = team.outbox[0]
            box.send(**entry)
            team.outbox.pop(0)
            self.store.save(team)
        self.notify()

    def send(self, team: Team, actor: str, to: str, summary: str, content: str) -> dict:
        self._sender(team, actor)
        if (
            not isinstance(summary, str)
            or not summary.strip()
            or not isinstance(content, str)
            or not content.strip()
        ):
            raise TeamError("文字消息需要简短摘要和正文。")
        if len(summary) > 256 or len(content) > 8000:
            raise TeamError("团队消息摘要或正文过长。")
        if to == "*":
            receivers = [
                "lead",
                *(m.id for m in team.members.values() if m.status != "retired"),
            ]
            receivers = [key for key in receivers if key != actor]
        else:
            receivers = [to if to == "lead" else self.resolve(team, to).id]
        uid = identifier()
        box = self.mailbox(team)
        delivered = []
        failed = []
        for receiver in receivers:
            try:
                box.send(actor, receiver, "text", summary, content, message_id=uid)
            except TeamError as error:
                failed.append({"recipient": receiver, "error": str(error)})
            else:
                delivered.append(receiver)
                self._attempts.pop(receiver, None)
        self.drive()
        self.notify()
        return {"id": uid, "delivered_to": delivered, "failed": failed}

    def submit_plan(self, team: Team, actor: str, text: str) -> str:
        self._sender(team, actor)
        member = self.resolve(team, actor)
        token = approvals.submit(member, text)
        self._record(
            team,
            actor,
            "lead",
            "plan_request",
            f"{member.name} 提交计划",
            text,
            payload={"request_id": token},
            uid=token,
        )
        self.store.save(team)
        self.flush(team)
        return token

    def decide_plan(
        self,
        team: Team,
        actor: str,
        to: str,
        token: str,
        approve: bool,
        feedback: str = "",
    ) -> None:
        self._sender(team, actor)
        if actor != "lead":
            raise TeamError("只有当前 Lead 可以审批计划。")
        member = self.resolve(team, to)
        approvals.decide(member, token, approve, feedback)
        self._record(
            team,
            actor,
            member.id,
            "plan_response",
            "计划已批准" if approve else "计划已拒绝",
            feedback,
            payload={"request_id": token, "approve": approve},
        )
        self.store.save(team)
        self.flush(team)
        self.drive()

    def shutdown_request(self, team: Team, actor: str, to: str) -> str:
        self._sender(team, actor)
        if actor != "lead":
            raise TeamError("只有当前 Lead 可以请求关闭成员。")
        member = self.resolve(team, to)
        member.shutdown = identifier()
        self._record(
            team,
            "lead",
            member.id,
            "shutdown_request",
            "请求停止",
            "",
            payload={"request_id": member.shutdown},
        )
        self.store.save(team)
        self.flush(team)
        self.drive()
        return member.shutdown

    def shutdown_response(
        self, team: Team, actor: str, token: str, approve: bool, detail: str
    ) -> None:
        self._sender(team, actor)
        member = self.resolve(team, actor)
        if not member.shutdown or token != member.shutdown or type(approve) is not bool:
            raise TeamError("关闭请求已失效。")
        member.shutdown = ""
        if approve:
            member.status = "retiring"
        self._record(
            team,
            actor,
            "lead",
            "shutdown_response",
            "同意停止" if approve else "拒绝停止",
            detail,
            payload={"request_id": token, "approve": approve},
        )
        self.store.save(team)
        self.flush(team)

    def drive(self) -> None:
        team = self.team
        if (
            team is None
            or team.status != "active"
            or self.runner is None
            or self._draining
        ):
            return
        box = self.mailbox(team)
        for member in team.members.values():
            if self.backend.running() + self.other_running() >= MAX_RUNNING:
                return
            if (
                member.status not in ("idle", "waiting_plan", "interrupted")
                or member.id not in self._holds
            ):
                continue
            job = self.backend.jobs.get(member.id)
            if job is not None and not job.done():
                continue
            try:
                messages = box.unread(member.id)
            except TeamError:
                continue
            if not messages or {item.id for item in messages} <= self._attempts.get(
                member.id, set()
            ):
                continue
            if member.plan.get("state") == "pending" and not any(
                item.kind == "shutdown_request" for item in messages
            ):
                continue
            self._attempts[member.id] = {item.id for item in messages}
            member.status = "running"
            member.round_id = identifier()
            self.store.save(team)
            self.backend.start(member.id, self._round(team, member))

    async def _round(self, team: Team, member: Member) -> None:
        result = ""
        state = "idle"
        assert self.runner is not None
        try:
            result = await self.runner(team, member)
        except asyncio.CancelledError:
            state = "interrupted"
        except (TeamError, WorktreeError, OSError) as error:
            result = str(error)
            state = "interrupted"
        finally:
            if member.status == "retiring":
                state = "retired"
            if member.plan.get("state") == "pending" and state == "idle":
                state = "waiting_plan"
            member.status = state
            if team.status == "active" and not self._draining:
                self._record(
                    team,
                    member.id,
                    "lead",
                    "member_result",
                    f"{member.name} {state}",
                    result[:8000],
                    payload={"round_id": member.round_id, "status": state},
                    uid=member.round_id,
                )
            self.store.save(team)
            try:
                self.flush(team)
            except TeamError:
                self.notify()
            asyncio.get_running_loop().call_soon(self.drive)

    async def pause(self, team: Team) -> None:
        async with self._gate:
            if team is not self.team:
                return
            self._draining = True
            team.status = "paused"
            self.store.save(team)
        try:
            await self.backend.stop({member.id for member in team.members.values()})
            for member in team.members.values():
                await self._release(member)
        finally:
            self.team = None
            self.runner = None
            self._attempts.clear()
            self._draining = False

    async def kill(self, team: Team, address: str) -> Member:
        self._active(team)
        member = self.resolve(team, address)
        member.status = "retiring"
        self.store.save(team)
        await self.backend.stop({member.id})
        member.status = "retired"
        self.store.save(team)
        return member

    async def _owned_tree(self, team: Team, member: Member) -> Worktree:
        tree = self.worktrees.find(member.tree_name)
        if (
            tree.id != member.tree_id
            or tree.team_owner != team.id
            or str(tree.path) != member.path
        ):
            raise WorktreeError("成员工作树身份不匹配。")
        await self.worktrees.validate(tree)
        return tree

    async def close(self, team: Team, *, force: bool) -> dict[str, str]:
        async with self._gate:
            if team is not self.team and team.status not in (
                "cleanup_pending",
                "paused",
            ):
                raise TeamError("团队未绑定。")
            if not force and any(
                m.status in ("starting", "running", "retiring")
                for m in team.members.values()
            ):
                raise TeamError("团队仍有运行中的队员。")
            self._draining = True
            team.status = "closing"
            self.store.save(team)
        try:
            await self.backend.stop({member.id for member in team.members.values()})
            results = {}
            for member in team.members.values():
                if self.team is not team and member.status in ("starting", "running"):
                    member.status = "interrupted"
                if member.id in team.retained and Path(member.path).exists():
                    results[member.name] = team.retained[member.id]
                    continue
                try:
                    await self._close_member(team, member)
                except (OSError, ValueError, WorktreeError) as error:
                    results[member.name] = f"{member.path} · {member.branch} · {error}"
                    team.retained[member.id] = results[member.name]
                    try:
                        tree = self.worktrees.find(member.tree_name)
                        if tree.team_owner == team.id and not tree.incomplete:
                            await self.worktrees.relinquish_team(
                                tree.name, team.id, member.tree_id
                            )
                            self._holds.discard(member.id)
                    except WorktreeError:
                        pass
                member.status = "retired"
                self.store.save(team)
            if results:
                team.status = "cleanup_pending"
                self.store.save(team)
            else:
                shutil.rmtree(safe_path(self.store.path(team.slug).parent))
            return results
        finally:
            for member in team.members.values():
                await self._release(member)
            if self.team is team:
                self.team = None
                self.runner = None
            self._draining = False

    async def _close_member(self, team: Team, member: Member) -> None:
        path = Path(member.path)
        try:
            registered = self.worktrees.find(member.tree_name)
        except WorktreeError:
            registered = None
        if registered is not None:
            tree = await self._owned_tree(team, member)
            result = await self.worktrees.remove(
                tree.name,
                own_hold=member.id in self._holds,
                team_owner=team.id,
                expected_id=tree.id,
                integration_ref=team.target,
            )
            if result.directory_removed:
                self._holds.discard(member.id)
            if not result.removed:
                raise TeamError(result.reason or "工作树清理未完成。")
        elif path.exists():
            raise TeamError("仍有未登记的工作树。")
        archive = SessionContext(Path(team.archive_root), member.session_id)
        if archive.session_dir.exists() and not await asyncio.to_thread(
            remove_session,
            archive,
            team_owner=f"{team.id}:{member.id}",
        ):
            raise TeamError("成员档案清理未完成。")
