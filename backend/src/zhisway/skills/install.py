from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import io
import re
import shutil
import stat
import zlib
from contextlib import suppress
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from tempfile import mkdtemp
from urllib.parse import quote, unquote, urljoin, urlsplit
from zipfile import BadZipFile, ZipFile

import httpx

from ..storage import try_file_lock
from .parser import MAX_MANIFEST, Skill, SkillError, parse_skill

MAX_DOWNLOAD = 8 * 1024 * 1024
MAX_EXPANDED = 16 * 1024 * 1024
MAX_ENTRIES = 128
_SKILLS_HOSTS = {"skills.sh", "www.skills.sh"}
_GITHUB_SEGMENT = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_VALID_ENTRY = re.compile(r"[^<>:\"/\\|?*\x00-\x1f]{1,120}")
_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"{prefix}{n}" for prefix in ("com", "lpt") for n in "123456789¹²³"),
}


def source_origin(source: str) -> tuple[str, str, int]:
    if (
        len(source) > 2_048
        or source != source.strip()
        or any(ch.isspace() or ord(ch) < 32 or ch == "\\" for ch in source)
    ):
        raise SkillError("安装来源地址格式无效")
    try:
        url = urlsplit(source)
        port = url.port
    except ValueError:
        raise SkillError("安装来源地址格式无效") from None
    scheme, host = url.scheme, url.hostname
    if url.username is not None or url.password is not None or url.fragment or not host:
        raise SkillError("安装来源需要是无内嵌凭据的地址")
    if scheme != "https" and not (
        scheme == "http" and host in {"127.0.0.1", "::1", "localhost"}
    ):
        raise SkillError("安装来源需要使用 HTTPS 或本机回环 HTTP")
    return scheme, host, port or (443 if scheme == "https" else 80)


async def _download(client: httpx.AsyncClient, location: str) -> tuple[bytes, str, str]:
    origin = source_origin(location)
    for _ in range(4):
        async with client.stream("GET", location) as response:
            if response.is_redirect:
                target = urljoin(location, response.headers.get("Location", ""))
                if source_origin(target) != origin:
                    raise SkillError("安装下载重定向超出已确认的来源")
                location = target
                continue
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes(65_536):
                data.extend(chunk)
                if len(data) > MAX_DOWNLOAD:
                    raise SkillError("安装下载超过大小上限")
            return bytes(data), response.headers.get("Content-Type", ""), location
    raise SkillError("安装下载重定向次数超限")


def _parts(name: str) -> tuple[str, ...]:
    parts = name.split("/")
    if len(parts) > 16 or any(
        part in ("", ".", "..")
        or part[-1:] in (".", " ")
        or not _VALID_ENTRY.fullmatch(part)
        or part.split(".")[0].casefold() in _RESERVED
        for part in parts
    ):
        raise SkillError("技能包含有无效路径")
    return tuple(parts)


def _package(files: dict[tuple[str, ...], bytes]) -> dict[tuple[str, ...], bytes]:
    found = [parts for parts in files if parts[-1] == "SKILL.md"]
    if len(found) != 1:
        raise SkillError("安装来源应含有唯一的 SKILL.md")
    parent = found[0][:-1]
    entries = {
        parts[len(parent) :]: value
        for parts, value in files.items()
        if parts[: len(parent)] == parent
    }
    folded = set()
    paths = set(entries)
    for parts in entries:
        key = tuple(part.casefold() for part in parts)
        if key in folded:
            raise SkillError("技能包包含重复路径")
        if any(parts[:i] in paths for i in range(1, len(parts))):
            raise SkillError("技能包包含文件与目录冲突路径")
        folded.add(key)
    return entries


def _zip(data: bytes) -> dict[tuple[str, ...], bytes]:
    with ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_ENTRIES:
            raise SkillError("技能包内条目过多")
        if sum(entry.file_size for entry in entries) > MAX_EXPANDED:
            raise SkillError("技能包解压超过大小上限")
        files = {}
        seen = set()
        for entry in entries:
            parts = _parts(entry.orig_filename.rstrip("/"))
            key = tuple(part.casefold() for part in parts)
            kind = stat.S_IFMT(entry.external_attr >> 16)
            if (
                key in seen
                or entry.flag_bits & 1
                or kind not in (0, stat.S_IFREG, stat.S_IFDIR)
            ):
                raise SkillError("技能包含重复路径、链接或加密条目")
            seen.add(key)
            if not entry.is_dir():
                files[parts] = archive.read(entry)
    return _package(files)


def local_package(filename: str, data: bytes) -> dict[tuple[str, ...], bytes]:
    """Read a chosen local package using the same path and size checks as downloads."""
    if not data or len(data) > MAX_DOWNLOAD:
        raise SkillError("技能包为空或超过大小上限")
    name = filename.casefold()
    if name == "skill.md":
        if len(data) > MAX_MANIFEST:
            raise SkillError("SKILL.md 超过容量上限")
        return {("SKILL.md",): data}
    if not name.endswith(".zip"):
        raise SkillError("请选择 SKILL.md 或 ZIP 技能包")
    try:
        return _zip(data)
    except SkillError:
        raise
    except (BadZipFile, EOFError, RuntimeError, OSError, ValueError, zlib.error):
        raise SkillError("无法读取 ZIP 技能包") from None


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            for key, value in attrs:
                if (
                    key == "href"
                    and value
                    and urlsplit(value).path.casefold().endswith(".zip")
                ):
                    self.links.add(value)


async def _github(
    client: httpx.AsyncClient, source: str
) -> dict[tuple[str, ...], bytes]:
    url = urlsplit(source)
    parts = _parts(unquote(url.path).strip("/"))
    if len(parts) < 2 or not all(_GITHUB_SEGMENT.fullmatch(item) for item in parts[:2]):
        raise SkillError("GitHub 来源需要指定仓库")
    owner, repo = parts[:2]
    base = f"https://api.github.com/repos/{owner}/{repo}"
    candidates: list[tuple[str, ...]] = [()]
    ref = ""
    if url.hostname in _SKILLS_HOSTS:
        if len(parts) != 3:
            raise SkillError("Skills.sh 来源需要指定单个技能")
        candidates = [("skills", parts[2]), (parts[2],)]
    elif len(parts) > 2:
        if len(parts) < 4 or parts[2] not in {"tree", "blob"}:
            raise SkillError("GitHub 来源需要使用仓库、tree 或 blob 地址")
        ref = "?ref=" + quote(parts[3], safe="")
        candidates = [parts[4:]]

    async def listing(path: tuple[str, ...]) -> dict | list:
        endpoint = base + "/contents/" + "/".join(quote(p, safe="") for p in path) + ref
        data, _, _ = await _download(client, endpoint)
        value = httpx.Response(200, content=data).json()
        if not isinstance(value, (dict, list)):
            raise SkillError("GitHub 内容响应格式无效")
        return value

    for path in candidates:
        try:
            listing_value = await listing(path)
            break
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 404:
                raise
    else:
        raise SkillError("在 GitHub 仓库中找不到该技能目录")

    async def blob(row: dict) -> bytes:
        sha = row.get("sha")
        if (
            row.get("type") != "file"
            or not isinstance(sha, str)
            or not re.fullmatch(r"[a-f0-9]{40,64}", sha)
        ):
            raise SkillError("GitHub 技能包包含不支持的资源")
        data, _, _ = await _download(client, f"{base}/git/blobs/{sha}")
        entry = httpx.Response(200, content=data).json()
        if not isinstance(entry, dict) or entry.get("encoding") != "base64":
            raise SkillError("GitHub 文件编码不受支持")
        return base64.b64decode("".join(entry["content"].splitlines()), validate=True)

    if isinstance(listing_value, dict):
        if not path or not path[-1].casefold().endswith(".md"):
            raise SkillError("GitHub 单文件来源需要 Markdown")
        return {("SKILL.md",): await blob(listing_value)}

    if not any(
        isinstance(row, dict) and row.get("name") == "SKILL.md" for row in listing_value
    ):
        raise SkillError("请指定包含 SKILL.md 的 GitHub 目录")
    files = {}
    total = count = 0
    pending = [(path, (), listing_value)]
    while pending:
        absolute, relative, rows = pending.pop()
        for row in rows:
            count += 1
            if count > MAX_ENTRIES or len(relative) >= 15:
                raise SkillError("GitHub 技能包内条目过多")
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                raise SkillError("GitHub 技能资源格式无效")
            name = _parts(row["name"])
            if len(name) != 1:
                raise SkillError("GitHub 技能包含有无效路径")
            if row.get("type") == "dir":
                subtree = await listing((*absolute, *name))
                if not isinstance(subtree, list):
                    raise SkillError("GitHub 技能目录已变化")
                pending.append(((*absolute, *name), (*relative, *name), subtree))
                continue
            name_parts = (*relative, *name)
            if name_parts in files:
                raise SkillError("GitHub 技能包包含重复路径")
            data = await blob(row)
            total += len(data)
            if total > MAX_EXPANDED:
                raise SkillError("GitHub 技能包超过大小上限")
            files[name_parts] = data
    return _package(files)


async def fetch_package(
    source: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> dict[tuple[str, ...], bytes]:
    origin = source_origin(source)
    try:
        async with (
            asyncio.timeout(45),
            httpx.AsyncClient(
                timeout=10,
                follow_redirects=False,
                trust_env=False,
                transport=transport,
            ) as client,
        ):
            if (
                origin[0] == "https"
                and origin[2] == 443
                and origin[1] in (_SKILLS_HOSTS | {"github.com"})
            ):
                return await _github(client, source)
            data, media, final_url = await _download(client, source)
            if data.startswith(b"PK"):
                return _zip(data)
            if "text/html" in media.casefold():
                index = _Links()
                index.feed(data.decode("utf-8"))
                targets = {urljoin(final_url, href) for href in index.links}
                if len(targets) != 1:
                    raise SkillError("目录索引需要明确指向单个 ZIP 条目")
                target = targets.pop()
                if source_origin(target) != origin:
                    raise SkillError("目录索引的 ZIP 超出已确认的来源")
                data, _, _ = await _download(client, target)
                return _zip(data)
            if urlsplit(final_url).path.casefold().endswith(".md"):
                return {("SKILL.md",): data}
            raise SkillError("安装来源没有返回 ZIP、目录索引或 Markdown")
    except (
        httpx.HTTPError,
        TimeoutError,
        OSError,
        BadZipFile,
        binascii.Error,
        UnicodeError,
        KeyError,
    ) as error:
        raise SkillError("技能包无法下载或解析，请检查来源和包格式") from error
    except ValueError as error:
        if isinstance(error, SkillError):
            raise
        raise SkillError("安装来源返回了无效数据") from error


@dataclass(frozen=True)
class PreparedInstall:
    skill: Skill
    target: Path
    previous: str | None
    staged: str | None


def _fingerprint(target: Path) -> str | None:
    if not target.exists() and not target.is_symlink():
        return None
    if target.resolve() != target or not target.is_dir():
        raise SkillError("已安装的目标目录无效")
    digest = hashlib.sha256()
    total = 0
    for index, item in enumerate(sorted(target.rglob("*"))):
        info = item.lstat()
        if index >= MAX_ENTRIES or item.resolve() != item:
            raise SkillError("已安装的技能目录无法安全覆盖")
        label = (
            item.relative_to(target).as_posix(),
            info.st_mode,
            info.st_size,
            info.st_mtime_ns,
            info.st_ino,
        )
        digest.update(repr(label).encode())
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise SkillError("技能目录包含非普通资源")
        with item.open("rb") as stream:
            while data := stream.read(65_536):
                total += len(data)
                if total > MAX_EXPANDED:
                    raise SkillError("技能目录大小超过覆盖复验上限")
                digest.update(data)
    return digest.hexdigest()


class InstallStage:
    def __init__(
        self, root: Path, package: dict[tuple[str, ...], bytes], tools: frozenset[str]
    ):
        self.root = root
        self.package = package
        self.tools = tools
        self._scratch: Path | None = None
        self._published = False
        self.directory: Path | None = None

    def _target(self, name: str) -> Path:
        canonical = self.root / name
        targets = {canonical} if canonical.exists() or canonical.is_symlink() else set()
        for directory in self.root.iterdir():
            if (
                directory == canonical
                or directory.name.startswith((".", "_"))
                or not directory.is_dir()
            ):
                continue
            try:
                if parse_skill(directory, "user").name == name:
                    targets.add(directory)
            except (OSError, RuntimeError, ValueError):
                continue
        if len(targets) > 1:
            raise SkillError("用户目录已有多个同名技能，请先处理目录冲突")
        return next(iter(targets), canonical)

    def prepare(self) -> PreparedInstall:
        if self.root.resolve() != self.root:
            raise SkillError("用户技能目录路径已重定向")
        self.root.mkdir(parents=True, exist_ok=True)
        self._scratch = Path(mkdtemp(dir=self.root, prefix=".install-"))
        stage = self._scratch / "package"
        stage.mkdir()
        self.directory = stage
        for parts, content in self.package.items():
            target = stage.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        skill = parse_skill(stage, "user")
        own = {spec.qualified for spec in skill.tools}
        missing = (
            {skill.tool_name(name) for name in skill.allowed_tools} - self.tools - own
        )
        if missing:
            raise SkillError("技能依赖工具不可用：" + ", ".join(sorted(missing)))
        target = self._target(skill.name)
        return PreparedInstall(skill, target, _fingerprint(target), _fingerprint(stage))

    def publish(self, prepared: PreparedInstall) -> None:
        stage = self.directory
        assert stage is not None
        if self.root.resolve() != self.root or stage.resolve() != stage:
            raise SkillError("已验证的安装目录路径发生变化")
        lock_path = self.root / ".install.lock"
        if lock_path.is_symlink():
            raise SkillError("技能安装锁路径无效")
        lock = try_file_lock(lock_path)
        if lock is None:
            raise SkillError("已有技能安装正在进行")
        target = prepared.target
        backup = stage.parent / "backup"
        try:
            if (
                parse_skill(stage, "user").version != prepared.skill.version
                or _fingerprint(stage) != prepared.staged
                or self._target(prepared.skill.name) != target
                or _fingerprint(target) != prepared.previous
            ):
                raise SkillError("确认后技能版本已变化，请重新安装")
            if prepared.previous is not None:
                target.rename(backup)
            try:
                stage.rename(target)
                self._published = True
            except OSError:
                if prepared.previous is not None:
                    try:
                        backup.rename(target)
                    except OSError as restore_error:
                        raise SkillError(
                            f"覆盖未完成，原技能备份保存在 {backup}"
                        ) from restore_error
                raise
        finally:
            lock.close()

    def close(self) -> None:
        scratch = self._scratch
        if (
            scratch is not None
            and scratch.parent == self.root
            and scratch.resolve() == scratch
        ):
            if not self._published and (scratch / "backup").exists():
                return
            with suppress(OSError):
                shutil.rmtree(scratch)
