from __future__ import annotations

import json
from dataclasses import dataclass, field

from ..compact.state import SessionContext
from ..compact.summary_prompt import SUMMARY_BRIDGE_TEXT, SummaryMessage
from ..llm import Message, ToolCall, ToolResult, Usage
from ..tool import parse_arguments
from .writer import OUTCOMES, Record, archive_path


@dataclass(frozen=True)
class SuccessfulTurn:
    turn_id: str
    user: str
    assistant: str


@dataclass
class LoadedSession:
    messages: list[Message] = field(default_factory=list)
    tool_ids: set[str] = field(default_factory=set)
    successful_turns: list[SuccessfulTurn] = field(default_factory=list)
    processed_turn_ids: set[str] = field(default_factory=set)
    last_activity: int | None = None
    # Inclusive, one-based physical JSONL lines, including invalid or partial lines.
    discard_range: tuple[int, int] | None = None
    title: str | None = None
    model: str | None = None
    usage: Usage = field(default_factory=Usage)
    usage_incomplete: bool = True


def _utf8_text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError
    value.encode("utf-8")
    return value


def _strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise TypeError
    return tuple(_utf8_text(item) for item in value)


def _text(data: dict, key: str, *, nonempty: bool = False) -> str:
    value = _utf8_text(data[key])
    if nonempty and not value.strip():
        raise ValueError
    return value


def _array(data: dict, key: str) -> list:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(x, dict) for x in value):
        raise ValueError
    return value


def _message(data: dict) -> Message:
    role = data["role"]
    content = _text(data, "content")
    calls = [
        ToolCall(
            _text(c, "id", nonempty=True),
            _text(c, "name", nonempty=True),
            _text(c, "input"),
        )
        for c in _array(data, "tool_calls")
    ]
    results = []
    for r in _array(data, "tool_results"):
        error = r.get("is_error", False)
        if not isinstance(error, bool):
            raise TypeError
        results.append(
            ToolResult(
                _text(r, "tool_call_id", nonempty=True), _text(r, "content"), error
            )
        )
    if (
        role not in ("user", "assistant", "tool")
        or (calls and role != "assistant")
        or (role == "tool") != bool(results)
    ):
        raise ValueError

    message_type = data.get("message_type")
    if message_type is None:
        return Message(role, content, calls, results)
    if message_type != "summary" or role != "user":
        raise ValueError
    originals = _strings(data["omitted_user_messages"])
    bridge = data["has_bridge"]
    end = data["summary_end"]
    if not isinstance(bridge, bool) or (
        end is not None and (type(end) is not int or not 0 <= end <= len(content))
    ):
        raise ValueError
    return SummaryMessage(
        role,
        content,
        omitted_user_messages=originals,
        has_bridge=bridge,
        summary_end=end,
    )


class _ToolBatch:
    """Stage an assistant request until all of its tool receipts are present."""

    def __init__(self) -> None:
        self.pending: list[Message] = []
        self.remaining: set[str] = set()

    def accept(self, message: Message) -> list[Message]:
        if message.role == "tool":
            ids = [r.tool_call_id for r in message.tool_results]
            if len(ids) != len(set(ids)) or not self.remaining.issuperset(ids):
                raise ValueError
            self.remaining.difference_update(ids)
            self.pending.append(message)
            if self.remaining:
                return []
            complete, self.pending = self.pending, []
            if len(complete) == 2:
                return complete
            receipts = [r for m in complete[1:] for r in m.tool_results]
            content = "\n".join(m.content for m in complete[1:] if m.content)
            return [complete[0], Message("tool", content, tool_results=receipts)]
        if self.pending:
            raise ValueError
        if message.tool_calls:
            # Messages decodes the raw argument string into the UTF-8 request body.
            # Check the same object here, preserving the archived spelling for replay.
            for call in message.tool_calls:
                arguments = parse_arguments(call.input)
                json.dumps(arguments, ensure_ascii=False).encode("utf-8")
            ids = [call.id for call in message.tool_calls]
            if len(set(ids)) != len(ids):
                raise ValueError
            self.remaining.update(ids)
            self.pending.append(message)
            return []
        return [message]


def _decode(data: dict, line: int) -> Record:
    if not isinstance(data, dict) or type(data.get("v")) is not int or data["v"] != 1:
        raise ValueError
    kind, ts = data["type"], data["ts"]
    if type(ts) is not int or ts < 0:
        raise ValueError
    turn = data.get("turn_id")
    if turn is not None:
        _text(data, "turn_id", nonempty=True)
    outcome = data.get("outcome")
    if outcome is not None and (not turn or outcome not in OUTCOMES):
        raise ValueError
    if kind == "message":
        origin = data.get("origin", "user")
        if origin not in ("user", "command"):
            raise ValueError
        model = _text(data, "model") if "model" in data else None
        return Record(kind, _message(data), turn, origin, outcome, model, ts=ts)
    if kind in ("turn_end", "rollback") and turn and (kind == "rollback" or outcome):
        return Record(kind, turn_id=turn, outcome=outcome, ts=ts)
    if kind == "memory_processed":
        return Record(
            kind, processed_turn_ids=_strings(data["processed_turn_ids"]), ts=ts
        )
    if kind == "usage":
        values = (data.get("input_tokens"), data.get("output_tokens"))
        incomplete = data.get("incomplete")
        if (
            any(type(value) is not int or value < 0 for value in values)
            or type(incomplete) is not bool
        ):
            raise ValueError("无效的用量记录")
        return Record(kind, ts=ts, usage=Usage(*values), usage_incomplete=incomplete)
    if kind not in ("compact", "resume_boundary") or "messages" not in data:
        raise ValueError
    messages = []
    batch = _ToolBatch()
    for item in _array(data, "messages"):
        message = _message(item)
        if isinstance(message, SummaryMessage) and messages:
            raise ValueError
        messages.extend(batch.accept(message))
    summary = (
        messages[0] if messages and isinstance(messages[0], SummaryMessage) else None
    )
    if kind == "compact" and summary is None:
        raise ValueError
    if (
        summary
        and summary.has_bridge
        and (
            len(messages) < 3
            or messages[1] != Message("assistant", SUMMARY_BRIDGE_TEXT)
            or messages[2].role != "user"
        )
    ):
        raise ValueError
    if batch.pending or not any(
        m.role == "user" and m.content.strip() for m in messages
    ):
        raise ValueError
    bounds = data.get("discard_range")
    if bounds is not None:
        if (
            not isinstance(bounds, list)
            or len(bounds) != 2
            or not all(type(n) is int for n in bounds)
            or not (1 <= bounds[0] <= bounds[1] < line)
        ):
            raise ValueError
        bounds = tuple(bounds)
    return Record(
        kind, turn_id=turn, messages=tuple(messages), discard_range=bounds, ts=ts
    )


def _effective(records: list[tuple[int, Record]]) -> list[tuple[int, Record]]:
    # Later repairs and rollbacks can invalidate earlier snapshots as well as messages.
    discarded: set[int] = set()
    rolled_back: set[str] = set()
    kept = []
    for line, record in reversed(records):
        if record.turn_id in rolled_back:
            continue
        if record.kind == "rollback":
            rolled_back.add(record.turn_id)
            continue
        if line in discarded and record.kind != "memory_processed":
            continue
        if record.discard_range:
            first, last = record.discard_range
            discarded.update(range(first, last + 1))
        kept.append((line, record))
    kept.reverse()
    return kept


def load_session(session: SessionContext) -> LoadedSession:
    """Read a stable candidate under its writer lock, or an advisory listing without it."""
    loaded = LoadedSession()
    records = []
    last_line = 0
    with archive_path(session).open("rb") as stream:
        for last_line, raw in enumerate(stream, 1):
            try:
                record = _decode(json.loads(raw.decode("utf8")), last_line)
            except (ValueError, UnicodeError, KeyError, TypeError, RecursionError):
                continue
            records.append((last_line, record))
            # Reservation survives rollback, discarded tails and compacted-away messages.
            messages = (record.message,) if record.message else record.messages
            loaded.tool_ids.update(c.id for m in messages for c in m.tool_calls)

    users: dict[str, str] = {}
    answers: dict[str, str] = {}
    successes: dict[str, SuccessfulTurn] = {}
    batch = _ToolBatch()
    pending_line = None
    pending_turn = None
    broken = False
    records = _effective(records)
    history_start = next(
        (i for i, r in reversed(records) if r.kind in ("compact", "resume_boundary")), 0
    )
    for line, record in records:
        kind, turn = record.kind, record.turn_id
        if record.usage is not None:
            loaded.usage = Usage(
                loaded.usage.input_tokens + record.usage.input_tokens,
                loaded.usage.output_tokens + record.usage.output_tokens,
            )
            loaded.usage_incomplete = record.usage_incomplete
            continue
        if kind in ("compact", "resume_boundary"):
            if line == history_start:
                loaded.messages = list(record.messages)
            batch = _ToolBatch()
            pending_line = None
            broken = False
            continue
        if kind == "memory_processed":
            loaded.processed_turn_ids.update(record.processed_turn_ids)
            continue
        if broken:
            continue
        if kind == "message":
            m = record.message
            if not batch.pending:
                pending_line, pending_turn = line, turn
            try:
                if turn != pending_turn:
                    raise ValueError
                complete = batch.accept(m)
            except (ValueError, TypeError, RecursionError):
                broken = True
                continue
            if not complete:
                continue
            pending_line = None
            if line > history_start:
                loaded.messages.extend(complete)
            loaded.last_activity = record.ts
            if (
                m.role == "user"
                and record.origin == "user"
                and not isinstance(m, SummaryMessage)
                and m.content.strip()
            ):
                if loaded.title is None:
                    title = " ".join(m.content.split())
                    loaded.title = title if len(title) <= 50 else title[:49] + "…"
                    loaded.model = record.model
                if turn:
                    users[turn] = m.content
            if turn and m.role == "assistant" and not m.tool_calls:
                answers[turn] = m.content
        if (
            record.outcome == "success"
            and not batch.pending
            and turn in users
            and answers.get(turn, "").strip()
        ):
            successes[turn] = SuccessfulTurn(turn, users[turn], answers[turn])
    if pending_line is not None:
        loaded.discard_range = (pending_line, last_line)
    loaded.successful_turns = list(successes.values())
    loaded.processed_turn_ids.intersection_update(successes)
    return loaded
