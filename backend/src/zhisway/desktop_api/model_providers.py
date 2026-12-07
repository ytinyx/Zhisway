"""Desktop-profile model providers, independent of the workspace YAML."""

import asyncio
import json
from base64 import b64decode, b64encode
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from ipaddress import ip_address
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..config import ProtocolName, ProviderConfig, effective_context_window
from ..storage import atomic_write_text, try_file_lock
from .model_capabilities import (
    MANUAL_CAPABILITY,
    PublicModelCatalog,
    ReasoningCapability,
    ReasoningMode,
    allows_generic_reasoning,
    effective_endpoint,
    known_capability,
    official_format,
    provider_capability,
    reasoning_fields,
)
from .provider_credentials import protect

_CATALOG_SIZE_LIMIT = 8 * 1024 * 1024
_DISCOVERY_PAGE_BYTES = 1024 * 1024
_DISCOVERY_MAX_PAGES = 8
_DISCOVERY_MAX_MODELS = 1000
_ANTHROPIC_VERSION = "2026-10-21"


@dataclass
class CatalogError(Exception):
    status: int
    code: str
    message: str


class ModelEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    model: str = Field(min_length=1, max_length=512)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    context_window: int = Field(default=0, strict=True, ge=0, le=100_000_000)
    reasoning: bool = Field(default=False, strict=True)
    reasoning_mode: ReasoningMode | None = None

    @property
    def mode(self) -> ReasoningMode:
        return self.reasoning_mode or ("manual" if self.reasoning else "auto")

    @field_validator("model", "name")
    @classmethod
    def printable(cls, value: str | None) -> str | None:
        if value is not None and not value.isprintable():
            raise ValueError("模型名称含有无效字符。")
        return value


class _ProviderConnection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    protocol: ProtocolName
    base_url: str | None = Field(default=None, max_length=2048)
    api_key: str = Field(default="", max_length=4096, repr=False)

    @field_validator("api_key")
    @classmethod
    def printable_key(cls, value: str) -> str:
        if value and not value.isprintable():
            raise ValueError("密钥含有无效字符。")
        return value


class DiscoverModelsInput(_ProviderConnection):
    provider_id: str | None = Field(default=None, min_length=1, max_length=128)


class ProviderInput(_ProviderConnection):
    name: str = Field(min_length=1, max_length=128)
    models: list[ModelEntry] = Field(min_length=1, max_length=256)

    @field_validator("name")
    @classmethod
    def printable(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("供应商名称含有无效字符。")
        return value


class ProviderRecord(ProviderInput):
    id: str
    capabilities: dict[str, ReasoningCapability] = Field(default_factory=dict)

    def reasoning_mode_for(self, model: ModelEntry) -> ReasoningMode:
        if model.mode == "manual" and not allows_generic_reasoning(
            self.protocol, self.base_url
        ):
            return "auto"
        return model.mode

    def capability_for(self, model: ModelEntry) -> ReasoningCapability | None:
        mode = self.reasoning_mode_for(model)
        if mode == "disabled":
            return None
        if mode == "manual":
            return MANUAL_CAPABILITY
        return self.capabilities.get(model.model) or known_capability(
            self.protocol, self.base_url, model.model
        )

    def config_for(self, model: ModelEntry) -> ProviderConfig:
        capability = self.capability_for(model)
        return ProviderConfig(
            name=model.name or model.model,
            protocol=self.protocol,
            api_key=self.api_key or "zhisway-loopback-without-credentials",
            model=model.model,
            base_url=self.base_url,
            context_window=model.context_window,
            reasoning_format=capability.format
            if capability
            else (official_format(self.protocol, self.base_url) or "openai"),
        )


class DefaultModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    provider_id: str = Field(min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=512)


class _CatalogData(BaseModel):
    providers: list[ProviderRecord] = Field(default_factory=list)
    default_model: DefaultModel | None = None


def _endpoint(value: str | None) -> str | None:
    if not value:
        return None
    try:
        raw = urlsplit(value)
        url = httpx.URL(value)
        if (
            value.isprintable()
            and url.scheme in ("http", "https")
            and url.host
            and raw.username is None
            and not any(character in value for character in "?#\\")
        ):
            return str(url).rstrip("/")
    except (httpx.InvalidURL, ValueError):
        pass
    raise CatalogError(422, "provider_url", "API 地址须为无凭据的 HTTP 或 HTTPS 地址。")


def _loopback(endpoint: str | None) -> bool:
    host = urlsplit(endpoint or "").hostname
    if host == "localhost":
        return True
    try:
        return host is not None and ip_address(host).is_loopback
    except ValueError:
        return False


def _connection_key(
    data: _CatalogData,
    body: _ProviderConnection,
    endpoint: str | None,
    provider_id: str | None,
) -> tuple[ProviderRecord | None, str]:
    current = next((item for item in data.providers if item.id == provider_id), None)
    if provider_id is not None and current is None:
        raise CatalogError(404, "provider", "模型供应商不存在。")
    api_key = body.api_key
    if current is not None and "api_key" not in body.model_fields_set:
        if current.protocol != body.protocol or current.base_url != endpoint:
            raise CatalogError(
                422, "provider_key", "更改协议或地址后，请重新输入密钥。"
            )
        api_key = current.api_key
    if not api_key and not _loopback(endpoint):
        raise CatalogError(422, "provider_key", "请填写模型供应商的 API 密钥。")
    return current, api_key


def _discovery_url(protocol: ProtocolName, endpoint: str | None) -> str:
    if protocol == "openai":
        return f"{endpoint or 'https://api.openai.com/v1'}/models"
    base = endpoint or "https://api.anthropic.com"
    suffix = "/models" if urlsplit(base).path.endswith("/v1") else "/v1/models"
    return base + suffix


async def _read_discovery_page(
    client: httpx.AsyncClient, url: str, params: dict[str, str]
) -> dict:
    data = bytearray()
    async with client.stream("GET", url, params=params) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes(chunk_size=8192):
            data.extend(chunk)
            if len(data) > _DISCOVERY_PAGE_BYTES:
                raise CatalogError(
                    502, "provider_discovery", "供应商返回的模型列表过大。"
                )
    payload = json.loads(data)
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise CatalogError(
            502, "provider_discovery", "供应商返回的模型列表格式不正确。"
        )
    return payload


def _valid_model_id(value: object, api_key: str) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 512
        and value == value.strip()
        and value.isprintable()
        and (not api_key or api_key not in value)
    )


async def _discover_models(
    protocol: ProtocolName, endpoint: str | None, api_key: str
) -> dict[str, ReasoningCapability | None]:
    url = _discovery_url(protocol, endpoint)
    headers = {}
    if protocol == "anthropic":
        headers["anthropic-version"] = _ANTHROPIC_VERSION
        if api_key:
            headers["x-api-key"] = api_key
    elif api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    models: dict[str, ReasoningCapability | None] = {}
    cursors: set[str] = set()
    params: dict[str, str] = {}
    try:
        async with (
            asyncio.timeout(10),
            httpx.AsyncClient(
                headers=headers,
                timeout=httpx.Timeout(8, connect=3),
                follow_redirects=False,
                trust_env=False,
            ) as client,
        ):
            for _ in range(_DISCOVERY_MAX_PAGES):
                page = await _read_discovery_page(client, url, params)
                for item in page["data"]:
                    model = item.get("id") if isinstance(item, dict) else None
                    if isinstance(model, str) and _valid_model_id(model, api_key):
                        metadata = provider_capability(protocol, endpoint, item)
                        if model not in models or metadata is not None:
                            models[model] = metadata
                        if len(models) == _DISCOVERY_MAX_MODELS:
                            return models
                if protocol != "anthropic" or page.get("has_more") is not True:
                    break
                cursor = page.get("last_id")
                if (
                    not isinstance(cursor, str)
                    or not _valid_model_id(cursor, api_key)
                    or cursor in cursors
                ):
                    break
                cursors.add(cursor)
                params = {"after_id": cursor}
    except (TimeoutError, httpx.TimeoutException):
        raise CatalogError(
            504, "provider_discovery", "获取模型列表超时，请重试。"
        ) from None
    except (httpx.HTTPError, ValueError, RecursionError):
        raise CatalogError(
            502,
            "provider_discovery",
            "无法获取模型列表，请检查接口地址、API 密钥和网络。",
        ) from None
    return models


class ModelProviders:
    def __init__(self, profile_dir: Path | None = None) -> None:
        self.path = profile_dir / "model-providers.dpapi" if profile_dir else None
        self.data = _CatalogData()
        self.secrets: set[str] = set()
        self.error = False
        self._catalog = PublicModelCatalog()
        self._discoveries: dict[
            tuple[ProtocolName, str, bytes],
            tuple[float, dict[str, ReasoningCapability | None]],
        ] = {}
        # An unreadable desktop profile must not prevent workspace YAML from loading.
        try:
            self._load()
        except CatalogError:
            pass

    def _load(self) -> None:
        if self.path is None:
            return
        try:
            with self.path.open("rb") as file:
                encrypted = file.read(_CATALOG_SIZE_LIMIT + 1)
            if len(encrypted) > _CATALOG_SIZE_LIMIT:
                raise ValueError("目录文件超出大小限制。")
            self.data = _CatalogData.model_validate_json(
                protect(b64decode(encrypted, validate=True), encrypt=False)
            )
        except FileNotFoundError:
            self.data = _CatalogData()
        except (OSError, ValueError, ValidationError):
            self.error = True
            raise CatalogError(
                503, "provider_storage", "无法读取本机模型供应商配置。"
            ) from None
        self.error = False
        self.secrets.update(
            item.api_key for item in self.data.providers if item.api_key
        )

    def _save(self, data: _CatalogData) -> None:
        if self.path is not None:
            try:
                encrypted = b64encode(
                    protect(data.model_dump_json().encode(), encrypt=True)
                )
                if len(encrypted) > _CATALOG_SIZE_LIMIT:
                    raise ValueError("目录文件超出大小限制。")
                atomic_write_text(self.path, encrypted.decode("ascii"))
            except (OSError, ValueError):
                raise CatalogError(
                    503, "provider_storage", "无法加密保存本机模型供应商配置。"
                ) from None
        self.data = data
        self.secrets.update(item.api_key for item in data.providers if item.api_key)

    def _update(self, operation: Callable[[_CatalogData], _CatalogData]) -> dict:
        if self.path is None:
            self._save(operation(self.data))
            return self.info()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lock = try_file_lock(self.path.with_suffix(".lock"))
        except OSError:
            raise CatalogError(
                503, "provider_storage", "无法打开本机模型供应商配置。"
            ) from None
        if lock is None:
            raise CatalogError(409, "provider_busy", "模型供应商配置正在更新，请重试。")
        try:
            self._load()
            self._save(operation(self.data))
        finally:
            lock.close()
        return self.info()

    def info(self) -> dict:
        if self.error:
            raise CatalogError(503, "provider_storage", "无法读取本机模型供应商配置。")
        return {
            "providers": [
                {
                    "id": provider.id,
                    "name": provider.name,
                    "protocol": provider.protocol,
                    "base_url": provider.base_url,
                    "has_api_key": bool(provider.api_key),
                    "models": [
                        self._model_info(provider, model) for model in provider.models
                    ],
                }
                for provider in self.data.providers
            ],
            "default_model": self.data.default_model.model_dump()
            if self.data.default_model
            else None,
        }

    def _model_info(self, provider: ProviderRecord, model: ModelEntry) -> dict:
        capability = provider.capability_for(model)
        return {
            "model": model.model,
            "name": model.name or model.model,
            "context_window": effective_context_window(provider.config_for(model)),
            "context_window_override": model.context_window,
            "reasoning": bool(capability and capability.levels),
            "reasoning_mode": provider.reasoning_mode_for(model),
            **reasoning_fields(capability),
        }

    def _discovery_key(
        self, protocol: ProtocolName, endpoint: str | None, api_key: str
    ) -> tuple[ProtocolName, str, bytes]:
        return (
            protocol,
            effective_endpoint(protocol, endpoint),
            sha256(api_key.encode()).digest(),
        )

    def _recent_discovery(
        self, protocol: ProtocolName, endpoint: str | None, api_key: str
    ) -> dict[str, ReasoningCapability | None]:
        key = self._discovery_key(protocol, endpoint, api_key)
        saved = self._discoveries.get(key)
        if saved is None:
            return {}
        received, models = saved
        if monotonic() - received > 900:
            self._discoveries.pop(key, None)
            return {}
        return models

    async def _lookup(
        self, protocol: ProtocolName, endpoint: str | None, api_key: str
    ) -> dict[str, ReasoningCapability | None]:
        models = await _discover_models(protocol, endpoint, api_key)
        unresolved = {
            model for model, capability in models.items() if capability is None
        }
        public = await self._catalog.capabilities(protocol, endpoint, unresolved)
        for model in unresolved:
            models[model] = public.get(model) or known_capability(
                protocol, endpoint, model
            )
        key = self._discovery_key(protocol, endpoint, api_key)
        self._discoveries.pop(key, None)
        if len(self._discoveries) >= 16:
            self._discoveries.pop(next(iter(self._discoveries)))
        self._discoveries[key] = (monotonic(), models)
        return models

    async def discover(self, body: DiscoverModelsInput) -> dict:
        if self.error and body.provider_id is not None:
            raise CatalogError(503, "provider_storage", "无法读取本机模型供应商配置。")
        endpoint = _endpoint(body.base_url)
        _, api_key = _connection_key(self.data, body, endpoint, body.provider_id)
        models = await self._lookup(body.protocol, endpoint, api_key)
        results = {
            model: reasoning_fields(capability)
            for model, capability in models.items()
            if capability and capability.levels
        }
        return {
            "models": list(models),
            **({"capabilities": results} if results else {}),
        }

    async def put(self, body: ProviderInput, provider_id: str | None = None) -> dict:
        endpoint = _endpoint(body.base_url)
        model_ids = {item.model for item in body.models}
        if len(model_ids) != len(body.models):
            raise CatalogError(
                422, "provider_models", "同一供应商内的模型标识不能重复。"
            )
        if any(item.mode == "manual" for item in body.models) and not (
            allows_generic_reasoning(body.protocol, endpoint)
        ):
            raise CatalogError(
                422, "provider_reasoning", "该协议或地址暂不支持推理等级。"
            )

        # Current clients opt into automatic lookup for custom endpoints too.
        # Older custom-provider edits keep their previous offline save path.
        should_lookup = official_format(body.protocol, endpoint) or any(
            model.reasoning_mode == "auto" for model in body.models
        )
        if not self.error and should_lookup:
            current, key = _connection_key(self.data, body, endpoint, provider_id)
            cached = self._recent_discovery(body.protocol, endpoint, key)
            saved = (
                current.capabilities
                if current and self._same_connection(current, body, endpoint, key)
                else {}
            )
            missing = any(
                model.mode == "auto"
                and model.model not in cached
                and model.model not in saved
                for model in body.models
            )
            if missing:
                try:
                    async with asyncio.timeout(4):
                        await self._lookup(body.protocol, endpoint, key)
                except (TimeoutError, CatalogError):
                    pass

        def update(data: _CatalogData) -> _CatalogData:
            current, api_key = _connection_key(data, body, endpoint, provider_id)
            saved = (
                current.capabilities
                if current and self._same_connection(current, body, endpoint, api_key)
                else {}
            )
            discovered = self._recent_discovery(body.protocol, endpoint, api_key)
            capabilities = {}
            for model in body.models:
                value = (
                    discovered[model.model]
                    if model.model in discovered
                    else saved.get(model.model)
                )
                if value is not None:
                    capabilities[model.model] = value
            replacement = ProviderRecord(
                id=provider_id or uuid4().hex,
                name=body.name,
                protocol=body.protocol,
                base_url=endpoint,
                api_key=api_key,
                models=body.models,
                capabilities=capabilities,
            )
            providers = [
                replacement if item is current else item for item in data.providers
            ]
            if current is None:
                providers.append(replacement)
            default = data.default_model
            if (
                default
                and default.provider_id == provider_id
                and default.model not in model_ids
            ):
                default = None
            return _CatalogData(providers=providers, default_model=default)

        return self._update(update)

    def _same_connection(
        self,
        current: ProviderRecord,
        body: ProviderInput,
        endpoint: str | None,
        api_key: str,
    ) -> bool:
        return (
            current.protocol == body.protocol
            and effective_endpoint(current.protocol, current.base_url)
            == effective_endpoint(body.protocol, endpoint)
            and current.api_key == api_key
        )

    def delete(self, provider_id: str) -> dict:
        def update(data: _CatalogData) -> _CatalogData:
            providers = [item for item in data.providers if item.id != provider_id]
            if len(providers) == len(data.providers):
                raise CatalogError(404, "provider", "模型供应商不存在。")
            default = data.default_model
            if default and default.provider_id == provider_id:
                default = None
            return _CatalogData(providers=providers, default_model=default)

        return self._update(update)

    def set_default(self, default: DefaultModel) -> dict:
        def update(data: _CatalogData) -> _CatalogData:
            if not any(
                item.id == default.provider_id
                and any(model.model == default.model for model in item.models)
                for item in data.providers
            ):
                raise CatalogError(404, "provider_model", "模型不存在。")
            return _CatalogData(providers=data.providers, default_model=default)

        return self._update(update)
