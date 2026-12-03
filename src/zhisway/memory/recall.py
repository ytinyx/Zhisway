import asyncio
import logging
import time
from datetime import UTC, datetime

import yaml

from ..llm import Provider, mask_credentials
from .prompts import SELECT_SYSTEM, _json, make_request, payload_budget, response_json
from .store import MemoryStore
from .types import INDEX_BYTES, Note

TIMEOUT_SECONDS = 8
logger = logging.getLogger(__name__)


def _candidates(stores: dict[str, MemoryStore]) -> list[Note]:
    result = []
    for store in stores.values():
        try:
            result.extend(store.scan(limit=200))
        except (OSError, ValueError, RuntimeError):
            continue
    return result


def _read_entries(
    stores: dict[str, MemoryStore], selected: list[Note], secrets: tuple[str, ...]
) -> tuple[str, ...]:
    entries = []
    for candidate in selected:
        try:
            note, body = stores[candidate.scope].body(candidate.filename)
            when = datetime.fromtimestamp(note.mtime, UTC).isoformat()
        except (OSError, ValueError, RuntimeError, yaml.YAMLError):
            continue
        if not body:
            continue
        stale = (
            "（已超过 24 小时，请核实）" if time.time() - note.mtime > 86_400 else ""
        )
        entry = mask_credentials(
            f"[{note.id}] {note.title} · {when}{stale}\n{body}", secrets
        )
        entries.append(entry)
    return tuple(entries)


def render_recall(entries: tuple[str, ...], *, max_bytes: int = INDEX_BYTES) -> str:
    header = "以下是先前记录的长期笔记，请按当前项目和权限核实。"
    remaining = min(max_bytes, INDEX_BYTES) - len(header.encode("utf-8"))
    sections = [header]
    for entry in entries:
        cost = len(entry.encode("utf-8")) + 2
        if cost <= remaining:
            sections.append(entry)
            remaining -= cost
    return "\n\n".join(sections) if len(sections) > 1 else ""


async def recall_entries(
    stores: dict[str, MemoryStore],
    provider: Provider,
    context_window: int,
    question: str,
    secrets: tuple[str, ...],
) -> tuple[str, ...]:
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            budget = payload_budget(context_window, SELECT_SYSTEM)
            payload = {
                "question": mask_credentials(question, secrets),
                "candidates": [],
            }
            remaining = budget - len(_json(payload).encode("utf-8"))
            if not question.strip() or remaining <= 0:
                return ()
            available = {}
            for note in await asyncio.to_thread(_candidates, stores):
                summary = {
                    k: mask_credentials(v, secrets) for k, v in note.summary().items()
                }
                cost = len(_json(summary).encode("utf-8")) + 1
                if remaining >= cost:
                    payload["candidates"].append(summary)
                    available[summary["id"]] = note
                    remaining -= cost
            if not available:
                return ()
            answer = await response_json(
                provider, make_request(SELECT_SYSTEM, payload, "recall")
            )
            if not isinstance(answer, dict) or not isinstance(
                answer.get("selected_memories"), list
            ):
                return ()
            selected = {}
            for key in answer["selected_memories"]:
                if isinstance(key, str) and key in available:
                    selected[key] = available[key]
                if len(selected) == 5:
                    break
            return await asyncio.to_thread(
                _read_entries, stores, list(selected.values()), secrets
            )
    except Exception as exc:  # noqa: BLE001
        # Provider and filesystem errors must not interrupt the main request.
        logger.warning("记忆召回失败（%s）", type(exc).__name__)
        return ()
