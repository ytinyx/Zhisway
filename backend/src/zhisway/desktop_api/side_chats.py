"""Persist desktop-side conversation lineage and its model and role binding."""

import json
import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from ..compact.layer1 import build_preview, spill_single
from ..compact.state import SESSION_ID, SessionContext
from ..llm import Message, mask_credentials
from ..session import Record, SessionWriter, load_session
from ..session.list import SIDE_CHAT_MARKER, candidates
from ..session.writer import managed_file
from ..storage import atomic_write_text
from ..subagent.fork import fork_messages


@dataclass(frozen=True)
class SideChat:
    parent_id: str
    request_hash: str
    role: str | None
    role_fingerprint: str | None
    model_key: str
    endpoint: str
    requested_title: str = ""

    @classmethod
    def load(cls, context: SessionContext) -> "SideChat | None":
        try:
            data = managed_file(context, context.session_id, SIDE_CHAT_MARKER)
            raw = json.loads(data.read_text(encoding="utf-8"))
            state = cls(**raw)
            if (
                not all(
                    isinstance(value, str)
                    for value in (
                        state.parent_id,
                        state.request_hash,
                        state.model_key,
                        state.endpoint,
                        state.requested_title,
                    )
                )
                or not SESSION_ID.fullmatch(state.parent_id)
                or state.parent_id == context.session_id
                or not state.model_key
                or not all(
                    re.fullmatch(r"[a-f0-9]{64}", value)
                    for value in (state.request_hash, state.endpoint)
                )
            ):
                raise ValueError
            if (state.role is not None or state.role_fingerprint is not None) and (
                not isinstance(state.role, str)
                or not re.fullmatch(r"[a-z0-9-]{1,32}", state.role)
                or not isinstance(state.role_fingerprint, str)
                or not re.fullmatch(r"[a-f0-9]{64}", state.role_fingerprint)
            ):
                raise ValueError
        except FileNotFoundError:
            return None
        except (TypeError, ValueError, RecursionError) as error:
            raise OSError("侧边聊天的关联记录无法读取。") from error
        return state

    def save(self, context: SessionContext) -> None:
        path = managed_file(context, context.session_id, SIDE_CHAT_MARKER)
        atomic_write_text(path, json.dumps(asdict(self), ensure_ascii=False) + "\n")


def side_chats(
    work_dir: Path, parent_id: str
) -> Iterator[tuple[SessionContext, SideChat, str]]:
    for context in candidates(work_dir):
        try:
            side_chat = SideChat.load(context)
            if (
                side_chat is not None
                and side_chat.parent_id == parent_id
                and (title := load_session(context).title)
            ):
                yield context, side_chat, title
        except (OSError, RuntimeError):
            continue


def request_hash(request_id: str) -> str:
    return sha256(request_id.encode("utf-8", errors="surrogatepass")).hexdigest()


def snapshot_messages(
    messages: list[Message],
    parent: SessionContext,
    branch: SessionContext,
    secrets: tuple[str, ...],
) -> tuple[Message, ...]:
    snapshot = fork_messages(messages)
    for message in snapshot:
        for result in message.tool_results:
            identifier = result.tool_call_id
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,180}", identifier):
                continue
            header = result.content.partition("\n")[0]
            old_relative = (
                (parent.spill_dir / identifier).relative_to(parent.work_dir).as_posix()
            )
            if not header.startswith("[工具结果共 ") or not header.endswith(
                f"字节，原文保存到 {old_relative}]"
            ):
                continue
            try:
                source = managed_file(
                    parent, parent.session_id, "tool-results", identifier
                )
                data = source.read_bytes()
            except FileNotFoundError:
                continue
            if header != f"[工具结果共 {len(data)} 字节，原文保存到 {old_relative}]":
                continue
            safe_text = mask_credentials(data.decode("utf-8"), secrets)
            path = spill_single(branch, identifier, safe_text)
            result.content = build_preview(
                safe_text,
                len(safe_text.encode("utf-8")),
                path.relative_to(branch.work_dir).as_posix(),
            )
    return tuple(snapshot)


async def seed_session(
    context: SessionContext, record: Record, secrets: tuple[str, ...]
) -> None:
    writer = SessionWriter.open(context, secrets=secrets)
    if writer is None:
        raise OSError("会话存档正在使用。")
    try:
        await writer.append_async(record)
    finally:
        await writer.aclose()
