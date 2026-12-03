import asyncio
import logging
from pathlib import Path

from ..llm import Provider, mask_credentials
from . import recall as selector
from .prompts import extraction_request, response_json
from .store import MemoryStore
from .types import Note, Operation, TurnSnapshot, clip_index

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

    def _snapshot(self):
        indexes = self._indexes()
        notes = [
            note for store in self._stores.values() for note in store.scan(version=True)
        ]
        return indexes, notes

    def _apply(self, raw: object, seen: dict[str, Note]):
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
            self._stores[scope].apply(operations, seen)

    async def extract(
        self, provider: Provider, context_window: int, turns: tuple[TurnSnapshot, ...]
    ) -> frozenset[str]:
        if not turns:
            return frozenset()
        try:
            indexes, notes = await _storage_call(self._snapshot)
            packet = extraction_request(
                context_window, turns, indexes, notes, self._secrets
            )
            if packet is None:
                return frozenset()
            request, ids, seen = packet
            operations = await response_json(provider, request)
            await _storage_call(self._apply, operations, seen)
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
