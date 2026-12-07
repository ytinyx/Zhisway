import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

from ..llm import Provider, mask_credentials
from . import recall as selector
from .prompts import extraction_request, response_json
from .store import MemoryStore
from .types import TYPE_SCOPE, Note, Operation, TurnSnapshot, clip_index

logger = logging.getLogger(__name__)


async def _storage_call(function, *args):
    # Snapshot reads can repair a dirty index. Finish in-flight writes before
    # returning control to the session that owns this extraction.
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


class MemoryManager:
    def __init__(
        self,
        work_dir: Path,
        *,
        user_home: Path | None = None,
        secrets: tuple[str, ...] = (),
    ):
        project = MemoryStore(work_dir, "project", secrets=secrets)
        user = MemoryStore(user_home or Path.home(), "user", secrets=secrets)
        shared = project.root == user.root
        if not shared:
            try:
                shared = (
                    project.root.resolve() == user.root.resolve()
                    or project.root.samefile(user.root)
                )
            except (OSError, RuntimeError):
                # A new project usually has no memory directory yet.
                pass
        self._stores = {"user": user} if shared else {"project": project, "user": user}
        self._secrets = secrets

    def _indexes(self) -> dict[str, str]:
        result = {}
        for scope, store in self._stores.items():
            try:
                result[scope] = store.index()
            except (OSError, ValueError, RuntimeError):
                logger.warning("无法读取%s级记忆索引", scope)
                result[scope] = ""
        return result

    def _sections(self) -> str:
        sections = [
            f"【{'项目' if scope == 'project' else '用户'}级记忆】\n{text}"
            for scope, text in self._indexes().items()
            if text.strip()
        ]
        return mask_credentials("\n\n".join(sections), self._secrets)

    def index_text(self) -> str:
        return clip_index(self._sections())

    async def request_index(self) -> str:
        return await _storage_call(self.index_text)

    def display_text(self) -> str:
        return self._sections() or "暂无长期记忆。"

    def list_files(self) -> dict[str, list[str]]:
        return {scope: store.files() for scope, store in self._stores.items()}

    def note_count(self) -> int:
        return sum(len(store.scan()) for store in self._stores.values())

    def directories(self) -> dict[str, Path]:
        return {scope: store.root for scope, store in self._stores.items()}

    def _store(self, scope: str) -> MemoryStore:
        if scope not in self._stores:
            raise ValueError("该范围没有独立的笔记目录")
        return self._stores[scope]

    def open_note(self, note_id: str) -> tuple[Note, str]:
        scope, _, filename = note_id.partition(":")
        return self._store(scope).editable(filename)

    def add_note(self, kind: str, slug: str, body: str) -> None:
        scope = TYPE_SCOPE.get(kind, "")
        title = next((line.strip() for line in body.splitlines() if line.strip()), "")
        title = title.encode("utf-8")[:512].decode("utf-8", errors="ignore")
        op = Operation.parse(
            {
                "op": "create",
                "scope": scope,
                "type": kind,
                "slug": slug,
                "title": title,
                "description": title,
                "body": body,
            },
            self._secrets,
        )
        self._store(scope).apply([op], {})

    def save_note(self, original: Note, body: str) -> None:
        slug = original.filename.removeprefix(original.kind + "_").removesuffix(".md")
        op = Operation.parse(
            {
                "op": "update",
                "scope": original.scope,
                "type": original.kind,
                "slug": slug,
                "title": original.title,
                "description": original.description,
                "body": body,
            },
            self._secrets,
        )
        self._store(original.scope).apply([op], {original.id: original})

    def clear_notes(self, scope: str) -> dict[str, int | None]:
        stores = self._stores if scope == "all" else {scope: self._store(scope)}
        results = {}
        for name, store in stores.items():
            try:
                results[name] = store.clear()
            except (OSError, ValueError, RuntimeError):
                results[name] = None
        return results

    def _snapshot(self):
        indexes, generations = {}, {}
        notes = []
        for scope, store in self._stores.items():
            indexes[scope], entries, generations[scope] = store.capture()
            notes.extend(entries)
        return indexes, notes, generations

    def _apply(self, raw: object, seen: dict[str, Note], generations: dict[str, str]):
        if not isinstance(raw, list) or len(raw) > 64:
            raise ValueError("无效的笔记操作列表")
        groups: dict[str, list[Operation]] = {}
        keys = set()
        for item in raw:
            op = Operation.parse(item, self._secrets)
            key = f"{op.scope}:{op.filename}"
            if op.scope not in self._stores:
                raise ValueError("此工作区没有独立的项目笔记目录")
            if key in keys or (op.op == "create") == (key in seen):
                raise ValueError("重复或过期的笔记操作")
            keys.add(key)
            groups.setdefault(op.scope, []).append(op)
        for scope, operations in groups.items():
            self._stores[scope].apply(operations, seen, generation=generations[scope])

    async def extract(
        self,
        provider: Provider,
        context_window: int,
        turns: tuple[TurnSnapshot, ...],
        *,
        commit: Callable[
            [frozenset[str], Callable[[], Awaitable[None]]], Awaitable[bool]
        ]
        | None = None,
    ) -> frozenset[str]:
        if not turns:
            return frozenset()
        try:
            indexes, notes, generations = await _storage_call(self._snapshot)
            packet = extraction_request(
                context_window, turns, indexes, notes, self._secrets
            )
            if packet is None:
                return frozenset()
            request, ids, seen = packet
            operations = await response_json(provider, request)

            async def apply() -> None:
                await _storage_call(self._apply, operations, seen, generations)

            if commit is None:
                await apply()
            elif not await commit(ids, apply):
                return frozenset()
            return ids
        except Exception as exc:  # noqa: BLE001
            logger.warning("记忆提取失败（%s）", type(exc).__name__)
            return frozenset()

    async def recall_entries(
        self, provider: Provider, context_window: int, question: str
    ) -> tuple[str, ...]:
        return await selector.recall_entries(
            self._stores, provider, context_window, question, self._secrets
        )

    async def recall(
        self, provider: Provider, context_window: int, question: str
    ) -> str:
        return selector.render_recall(
            await self.recall_entries(provider, context_window, question)
        )
