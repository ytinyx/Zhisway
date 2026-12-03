import asyncio
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from zhisway.config import WorktreeConfig
from zhisway.storage import FileLock, atomic_write_text, try_file_lock

from .changes import protect_ref, protected_tip
from .cleanup import cleanup_error, stale
from .models import Removal, Worktree, WorktreeError
from .setup import PreparedRemoval, prepare_tree
from .slug import TEMPORARY, flatten


async def git(cwd: Path, *args: str) -> str:
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in {"GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}
    }
    environment.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    try:
        child = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=cwd,
            env=environment,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await child.communicate()
        except asyncio.CancelledError:
            if child.returncode is None:
                try:
                    child.kill()
                except ProcessLookupError:
                    pass
                await child.wait()
            raise
    except OSError as error:
        raise WorktreeError("无法执行 Git。") from error
    if child.returncode:
        detail = stderr.decode("utf-8", errors="replace").strip()
        raise WorktreeError(detail or f"Git 操作失败（{child.returncode}）。")
    return stdout.decode("utf-8", errors="surrogateescape")


async def checkouts(source: Path) -> dict[Path, str]:
    raw = await git(source, "worktree", "list", "--porcelain", "-z")
    all_trees = {}
    for record in raw.split("\0\0"):
        fields = record.split("\0")
        if not fields[0].startswith("worktree "):
            continue
        path = Path(fields[0].removeprefix("worktree ")).resolve()
        branch = next(
            (value[7:] for value in fields if value.startswith("branch ")), ""
        )
        all_trees[path] = branch
    return all_trees


async def common_dir(source: Path) -> Path:
    return Path(
        (
            await git(source, "rev-parse", "--path-format=absolute", "--git-common-dir")
        ).rstrip("\n")
    ).resolve()


def timestamp() -> str:
    return datetime.now(UTC).isoformat()


class Manager:
    def __init__(self, root: Path, common: Path, guard: FileLock) -> None:
        self.config = WorktreeConfig()
        self.root = root
        self.common = common
        self.directory = root / ".zhisway" / "worktrees"
        self.ledger = common / "zhisway" / "worktrees.json"
        self._guard = guard
        self._operations = asyncio.Lock()
        self._holds: dict[str, int] = {}
        self._trees: dict[str, Worktree] = {}
        self._closed = False
        self._read()

    @classmethod
    async def open(
        cls, source: Path, config: WorktreeConfig | None = None
    ) -> "Manager":
        source = source.resolve()
        if (await git(source, "rev-parse", "--is-inside-work-tree")).strip() != "true":
            raise WorktreeError("当前目录不是 Git 工作区。")
        common = await common_dir(source)
        root = next(iter(await checkouts(source)), None)
        if (
            root is None
            or not root.is_dir()
            or (await git(root, "rev-parse", "--is-bare-repository")).strip() == "true"
        ):
            raise WorktreeError("找不到 Git 主工作区。")
        local = common / "zhisway"
        try:
            local.mkdir(exist_ok=True)
            if local.resolve() != local:
                raise WorktreeError("工作树登记目录指向外部位置。")
            lock = try_file_lock(local / "worktree.lock")
        except OSError as error:
            raise WorktreeError("无法访问工作树登记。") from error
        if lock is None:
            raise WorktreeError("此仓库的工作树正由另一 Zhisway 进程管理。")
        try:
            manager = cls(root, common, lock)
            manager.config = config or WorktreeConfig()
            return manager
        except BaseException:
            lock.close()
            raise

    def _read(self) -> None:
        if not self.ledger.exists():
            return
        try:
            data = json.loads(self.ledger.read_text(encoding="utf-8"))
            if data.get("version") != 1 or not isinstance(data["trees"], list):
                raise ValueError
            for record in data["trees"]:
                tree = Worktree.from_record(record)
                flat = flatten(tree.name)
                if (
                    tree.path != self.directory / flat
                    or tree.branch != f"worktree-{flat}"
                    or not re.fullmatch(r"[0-9a-f]{32}", tree.id)
                    or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tree.base_commit)
                    or tree.name.casefold() in self._trees
                ):
                    raise ValueError
                self._trees[tree.name.casefold()] = tree
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            raise WorktreeError("工作树登记损坏，已停止管理和清理。") from error

    def _save(self) -> None:
        data = {"version": 1, "trees": [tree.record() for tree in self._trees.values()]}
        try:
            atomic_write_text(
                self.ledger, json.dumps(data, ensure_ascii=True, indent=2) + "\n"
            )
        except OSError as error:
            raise WorktreeError("无法保存工作树登记。") from error

    async def close(self) -> None:
        async with self._operations:
            if not self._closed:
                self._guard.close()
                self._closed = True

    def list(self) -> tuple[Worktree, ...]:
        return tuple(sorted(self._trees.values(), key=lambda item: item.name))

    def busy(self, name: str) -> bool:
        return self._holds.get(name.casefold(), 0) > 0

    def find(self, name: str) -> Worktree:
        tree = self._trees.get(name.casefold())
        if tree is None or tree.name != name:
            raise WorktreeError("找不到该受管工作树。")
        return tree

    async def _owner_marker(self, path: Path) -> Path:
        raw = await git(path, "rev-parse", "--absolute-git-dir")
        administrative = Path(raw.rstrip("\n")).resolve()
        if administrative.parent != self.common / "worktrees":
            raise WorktreeError("工作树 Git 管理身份无效。")
        marker = administrative / "zhisway-owner"
        if marker.resolve() != marker:
            raise WorktreeError("工作树身份文件指向外部位置。")
        return marker

    async def validate(self, tree: Worktree, *, resume_removal: bool = False) -> None:
        if (
            (tree.incomplete and not resume_removal)
            or not tree.path.is_dir()
            or tree.path.resolve() != tree.path
        ):
            raise WorktreeError("工作树路径已经失效。")
        if self.directory.resolve() != self.directory:
            raise WorktreeError("工作树根目录指向外部位置。")
        if (await checkouts(self.root)).get(tree.path) != f"refs/heads/{tree.branch}":
            raise WorktreeError("Git 工作树登记或分支已变化。")
        checkout = Path(
            (await git(tree.path, "rev-parse", "--show-toplevel")).rstrip("\n")
        )
        if (
            checkout.resolve() != tree.path
            or await common_dir(tree.path) != self.common
        ):
            raise WorktreeError("Git 工作树不属于当前仓库。")
        marker = await self._owner_marker(tree.path)
        try:
            matches = marker.read_bytes() == tree.id.encode("ascii")
        except OSError as error:
            raise WorktreeError("工作树身份记录缺失或不可读。") from error
        if not matches:
            raise WorktreeError("工作树身份与登记不符。")

    async def capture(self, source: Path) -> str:
        if await common_dir(source) != self.common:
            raise WorktreeError("发起目录不属于当前仓库。")
        return (await git(source, "rev-parse", "--verify", "HEAD^{commit}")).strip()

    async def create(
        self,
        name: str,
        source: Path,
        *,
        manual: bool = True,
        base: str = "HEAD",
        reuse: bool = True,
        team_owner: str = "",
    ) -> Worktree:
        try:
            flat = flatten(name)
        except ValueError as error:
            raise WorktreeError(str(error)) from error
        if team_owner and (
            manual
            or not re.fullmatch(r"[a-f0-9]{32}", team_owner)
            or not name.startswith("team-")
            or "/" not in name
        ):
            raise WorktreeError("团队工作树归属无效。")
        if not manual and not team_owner and not TEMPORARY.fullmatch(name):
            raise WorktreeError("无效的临时工作树名称。")
        async with self._operations:
            existing = self._trees.get(name.casefold())
            if existing is not None:
                if (
                    not reuse
                    or existing.name != name
                    or existing.manual != manual
                    or existing.team_owner != team_owner
                ):
                    raise WorktreeError("工作树名称已被占用。")
                await self.validate(existing)
                return existing
            source = source.resolve()
            if await common_dir(source) != self.common:
                raise WorktreeError("发起目录不属于当前仓库。")
            commit = (
                await git(
                    source,
                    "rev-parse",
                    "--verify",
                    "--end-of-options",
                    f"{base}^{{commit}}",
                )
            ).strip()
            path = self.directory / flat
            branch = f"worktree-{flat}"
            await git(source, "check-ref-format", f"refs/heads/{branch}")
            if self.directory.resolve() != self.directory:
                raise WorktreeError("工作树根目录指向外部位置。")
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                collision = any(
                    child.name.casefold() == flat.casefold()
                    for child in self.directory.iterdir()
                )
            except OSError as error:
                raise WorktreeError("无法访问工作树目录。") from error
            refs = await git(
                self.root, "for-each-ref", "--format=%(refname)", "refs/heads"
            )
            if (
                collision
                or f"refs/heads/{branch}".casefold() in refs.lower().splitlines()
            ):
                raise WorktreeError("已有同名目录或 Git 分支。")
            try:
                with TemporaryDirectory(prefix="zhisway-no-hooks-") as hooks:
                    await git(
                        source,
                        "-c",
                        f"core.hooksPath={hooks}",
                        "worktree",
                        "add",
                        "-b",
                        branch,
                        str(path),
                        commit,
                    )
            except WorktreeError as error:
                raise WorktreeError(
                    f"创建工作树失败。检查路径 {path}。{error}"
                ) from error
            moment = timestamp()
            tree = Worktree(
                uuid4().hex,
                name,
                path,
                branch,
                source,
                base,
                commit,
                moment,
                moment,
                manual,
                team_owner=team_owner,
            )
            try:
                marker = await self._owner_marker(path)
                atomic_write_text(marker, tree.id)
                self._trees[name.casefold()] = tree
                self._save()
            except OSError as error:
                raise WorktreeError(
                    f"工作树已在 {path} 创建，但无法保存身份。"
                ) from error
            except WorktreeError as error:
                self._trees.pop(name.casefold(), None)
                raise WorktreeError(f"工作树已在 {path} 创建。{error}") from error
            await prepare_tree(tree, self.config, git)
            self._save()
            return tree

    async def acquire(
        self,
        name: str,
        *,
        exclusive: bool = False,
        retain: bool = False,
        expected_id: str | None = None,
        team_owner: str = "",
    ) -> Worktree:
        async with self._operations:
            tree = self.find(name)
            if tree.team_owner != team_owner:
                raise WorktreeError("工作树由团队管理。")
            if expected_id is not None and tree.id != expected_id:
                raise WorktreeError("工作树身份已变化。")
            if exclusive and self.busy(name):
                raise WorktreeError("工作树正在使用。")
            await self.validate(tree)
            prior = tree.retained, tree.touched
            tree.retained = tree.retained or retain
            tree.touched = timestamp()
            try:
                self._save()
            except WorktreeError:
                tree.retained, tree.touched = prior
                raise
            key = name.casefold()
            self._holds[key] = self._holds.get(key, 0) + 1
            return tree

    async def release(self, name: str) -> None:
        async with self._operations:
            self._release(name)

    def _release(self, name: str) -> None:
        key = name.casefold()
        if self._holds.get(key, 0) > 1:
            self._holds[key] -= 1
        else:
            self._holds.pop(key, None)

    async def remove(
        self,
        name: str,
        *,
        discard: bool = False,
        own_hold: bool = False,
        team_owner: str = "",
        integration_ref: str = "",
        expected_id: str | None = None,
    ) -> Removal:
        async with self._operations:
            tree = self.find(name)
            if tree.team_owner != team_owner or (team_owner and discard):
                raise WorktreeError("工作树由团队管理。")
            if expected_id and tree.id != expected_id:
                raise WorktreeError("工作树身份已变化。")
            if self._holds.get(name.casefold(), 0) > int(own_hold):
                raise WorktreeError("工作树正在使用。")
            retry = bool(team_owner and tree.incomplete and tree.removal_tip)
            if retry and not tree.path.exists():
                report = await self._resume_team_removal(tree, integration_ref)
            else:
                if retry:
                    await self._restart_team_removal(tree)
                report = await self._remove(
                    tree, discard, integration_ref if team_owner else ""
                )
            if report.directory_removed and own_hold:
                self._release(name)
            return report

    async def relinquish_team(self, name: str, owner: str, expected_id: str) -> None:
        async with self._operations:
            tree = self.find(name)
            if tree.team_owner != owner or tree.id != expected_id:
                raise WorktreeError("工作树身份已变化。")
            if self._holds.get(name.casefold(), 0) > 1:
                raise WorktreeError("工作树正在使用。")
            old_retained = tree.retained
            tree.team_owner, tree.retained = "", True
            try:
                self._save()
            except WorktreeError:
                tree.team_owner, tree.retained = owner, old_retained
                raise
            self._release(name)

    async def _restart_team_removal(self, tree: Worktree) -> None:
        await self.validate(tree, resume_removal=True)
        backup = next(tree.path.parent.glob(f".remove-{tree.id}-*"), None)
        if backup is not None:
            raise WorktreeError(f"请先核对上次清理留下的恢复产物 {backup}。")
        removal_tip = tree.removal_tip
        tree.incomplete, tree.removal_tip = False, ""
        try:
            self._save()
        except WorktreeError:
            tree.incomplete, tree.removal_tip = True, removal_tip
            raise

    async def _remove(
        self, tree: Worktree, discard: bool, integration_ref: str = ""
    ) -> Removal:
        await self.validate(tree)
        ref = f"refs/heads/{tree.branch}"
        tip = (
            (await git(tree.path, "rev-parse", "--verify", ref)).strip()
            if discard
            else await protected_tip(tree, git, integration_ref)
        )
        tree.incomplete = True
        tree.removal_tip = tip if tree.team_owner else ""
        try:
            self._save()
        except WorktreeError:
            tree.incomplete, tree.removal_tip = False, ""
            raise

        preparation = PreparedRemoval(tree)
        try:
            if not discard:
                preparation.stage()
            flags = ("--force",) if discard else ()
            await git(self.root, "worktree", "remove", *flags, str(tree.path))
        except (WorktreeError, OSError, asyncio.CancelledError) as error:
            still_present = tree.path.exists()
            # Git can fail after moving some files. Preserve a recoverable copy if
            # the checkout itself disappeared before the operation finished.
            recovery = (
                preparation.finish(restore=True)
                if still_present
                else f"准备产物仍保存在 {preparation.directory}。"
                if preparation.directory
                else ""
            )
            if still_present:
                tree.incomplete = bool(recovery)
                if not tree.incomplete:
                    tree.removal_tip = ""
                self._save()
            if isinstance(error, asyncio.CancelledError):
                raise
            if not still_present:
                return Removal(True, False, f"{error} {recovery}".strip())
            raise WorktreeError(f"{error} {recovery}".strip()) from error

        recovery = preparation.finish(restore=False)
        try:
            if ref in (await checkouts(self.root)).values():
                raise WorktreeError("分支仍供另一工作树使用。")
            await git(self.root, "update-ref", "-d", ref, tip)
        except WorktreeError as error:
            return Removal(True, False, f"{error} {recovery}".strip())

        return self._forget_removal(tree, recovery)

    async def _resume_team_removal(
        self, tree: Worktree, integration_ref: str
    ) -> Removal:
        branches = await checkouts(self.root)
        ref = f"refs/heads/{tree.branch}"
        if (
            tree.path.resolve() != tree.path
            or tree.path in branches
            or ref in branches.values()
            or any(tree.path.parent.glob(f".remove-{tree.id}-*"))
        ):
            return Removal(True, False, "仍有工作树登记或恢复产物，需要人工核对。")
        tip = (
            await git(self.root, "for-each-ref", "--format=%(objectname)", ref)
        ).strip()
        if tip:
            if tip != tree.removal_tip:
                return Removal(True, False, "分支在上次清理后发生变化。")
            await protect_ref(tree, git, self.root, tip, integration_ref)
            await git(self.root, "update-ref", "-d", ref, tip)
        return self._forget_removal(tree, "")

    def _forget_removal(self, tree: Worktree, recovery: str) -> Removal:
        key = tree.name.casefold()
        self._trees.pop(key)
        try:
            self._save()
        except WorktreeError as error:
            self._trees[key] = tree
            return Removal(True, True, f"{error} {recovery}".strip(), settled=False)
        return Removal(True, True, recovery, settled=not recovery)

    async def cleanup(self, expected: Worktree) -> Removal:
        async with self._operations:
            try:
                tree = self.find(expected.name)
                if (
                    tree.id != expected.id
                    or tree.manual
                    or tree.team_owner
                    or tree.retained
                    or self.busy(tree.name)
                ):
                    return Removal(False, False, "保留工作树。")
                return await self._remove(tree, False)
            except WorktreeError as error:
                return Removal(False, False, cleanup_error(error))

    async def sweep(self, now: datetime | None = None) -> list[str]:
        when = now or datetime.now(UTC)
        removed = []
        for tree in self.list():
            if stale(tree, when) and (await self.cleanup(tree)).removed:
                removed.append(tree.name)
        return removed


async def ignored_worktree_directory(manager: Manager) -> bool:
    try:
        await git(manager.root, "check-ignore", "--quiet", "--", ".zhisway/worktrees/")
    except WorktreeError:
        return False
    return True
