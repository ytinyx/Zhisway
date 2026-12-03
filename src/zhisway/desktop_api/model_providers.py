"""Desktop-profile model providers, independent of the workspace YAML."""

from base64 import b64decode, b64encode
from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..config import ProtocolName, ProviderConfig, effective_context_window
from ..storage import atomic_write_text, try_file_lock
from .provider_credentials import protect

_CATALOG_SIZE_LIMIT = 8 * 1024 * 1024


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

    @field_validator("model", "name")
    @classmethod
    def printable(cls, value: str | None) -> str | None:
        if value is not None and not value.isprintable():
            raise ValueError("模型名称含有无效字符。")
        return value


class ProviderInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=128)
    protocol: ProtocolName
    base_url: str | None = Field(default=None, max_length=2048)
    api_key: str = Field(default="", max_length=4096, repr=False)
    models: list[ModelEntry] = Field(min_length=1, max_length=256)

    @field_validator("name", "api_key")
    @classmethod
    def printable(cls, value: str) -> str:
        if value and not value.isprintable():
            raise ValueError("供应商名称或密钥含有无效字符。")
        return value


class ProviderRecord(ProviderInput):
    id: str

    def config_for(self, model: ModelEntry) -> ProviderConfig:
        return ProviderConfig(
            name=model.name or model.model,
            protocol=self.protocol,
            api_key=self.api_key or "zhisway-loopback-without-credentials",
            model=model.model,
            base_url=self.base_url,
            context_window=model.context_window,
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


class ModelProviders:
    def __init__(self, profile_dir: Path | None = None) -> None:
        self.path = profile_dir / "model-providers.dpapi" if profile_dir else None
        self.data = _CatalogData()
        self.secrets: set[str] = set()
        self.error = False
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
                        {
                            "model": model.model,
                            "name": model.name or model.model,
                            "context_window": effective_context_window(
                                provider.config_for(model)
                            ),
                            "context_window_override": model.context_window,
                            "reasoning": model.reasoning,
                        }
                        for model in provider.models
                    ],
                }
                for provider in self.data.providers
            ],
            "default_model": self.data.default_model.model_dump()
            if self.data.default_model
            else None,
        }

    def put(self, body: ProviderInput, provider_id: str | None = None) -> dict:
        endpoint = _endpoint(body.base_url)
        model_ids = {item.model for item in body.models}
        if len(model_ids) != len(body.models):
            raise CatalogError(
                422, "provider_models", "同一供应商内的模型标识不能重复。"
            )
        if any(item.reasoning for item in body.models) and (
            body.protocol != "openai"
            or urlsplit(endpoint or "").hostname == "api.deepseek.com"
        ):
            raise CatalogError(
                422, "provider_reasoning", "该协议或地址暂不支持推理等级。"
            )

        def update(data: _CatalogData) -> _CatalogData:
            current = next(
                (item for item in data.providers if item.id == provider_id), None
            )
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

            replacement = ProviderRecord(
                id=provider_id or uuid4().hex,
                name=body.name,
                protocol=body.protocol,
                base_url=endpoint,
                api_key=api_key,
                models=body.models,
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
