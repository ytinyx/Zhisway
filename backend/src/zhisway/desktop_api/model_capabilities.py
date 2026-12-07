"""Resolve selectable reasoning levels for an exact model and API route."""

import asyncio
import json
from time import monotonic
from typing import Literal, cast
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict

from ..config import ProtocolName, ReasoningEffort, ReasoningFormat

ReasoningSource = Literal["provider", "catalog", "manual"]
ReasoningMode = Literal["auto", "disabled", "manual"]

_DEFAULT_ENDPOINTS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
}
_FORMATS: dict[tuple[str, str], ReasoningFormat] = {
    ("openai", "https://api.openai.com/v1"): "openai",
    ("openai", "https://api.deepseek.com"): "deepseek",
    ("openai", "https://api.deepseek.com/v1"): "deepseek",
    ("openai", "https://api.xiaomimimo.com/v1"): "mimo",
    ("anthropic", "https://api.anthropic.com"): "anthropic",
}
_MIMO_MODELS = {"mimo-v2.6-flash", "mimo-v2.6-pro", "mimo-v2.6-pro-ultraspeed"}
_DEEPSEEK_MODELS = {"deepseek-flash", "deepseek-v4-pro"}
_OPENAI_LEVELS: tuple[ReasoningEffort, ...] = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)
_ANTHROPIC_LEVELS: tuple[ReasoningEffort, ...] = (
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)
_DEEPSEEK_LEVELS: tuple[ReasoningEffort, ...] = ("low", "high", "max")


class ReasoningCapability(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    format: ReasoningFormat
    levels: tuple[ReasoningEffort, ...]
    source: ReasoningSource
    default: ReasoningEffort | None = None


MANUAL_CAPABILITY = ReasoningCapability(
    format="openai", levels=("low", "medium", "high"), source="manual"
)


def reasoning_fields(capability: ReasoningCapability | None) -> dict:
    result: dict = {"reasoning_levels": list(capability.levels) if capability else []}
    if capability and capability.levels:
        result["reasoning_source"] = capability.source
        if capability.default is not None:
            result["reasoning_default"] = capability.default
    return result


def effective_endpoint(protocol: ProtocolName, endpoint: str | None) -> str:
    return endpoint.rstrip("/") if endpoint else _DEFAULT_ENDPOINTS[protocol]


def official_format(
    protocol: ProtocolName, endpoint: str | None
) -> ReasoningFormat | None:
    return _FORMATS.get((protocol, effective_endpoint(protocol, endpoint)))


def allows_generic_reasoning(protocol: ProtocolName, endpoint: str | None) -> bool:
    return protocol == "openai" and urlsplit(endpoint or "").hostname not in {
        "api.deepseek.com",
        "api.xiaomimimo.com",
    }


def known_capability(
    protocol: ProtocolName, endpoint: str | None, model: str
) -> ReasoningCapability | None:
    format = official_format(protocol, endpoint)
    if format == "deepseek" and model in _DEEPSEEK_MODELS:
        levels = (
            ("off", "low", "high", "max")
            if model == "deepseek-flash"
            else ("off", "high", "max")
        )
        return ReasoningCapability(
            format=format, levels=levels, source="catalog", default="high"
        )
    if format == "mimo" and model in _MIMO_MODELS:
        return ReasoningCapability(
            format=format, levels=("off", "on"), source="catalog", default="on"
        )
    return None


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _levels(
    value: object, allowed: tuple[ReasoningEffort, ...]
) -> tuple[ReasoningEffort, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(
        dict.fromkeys(
            cast(ReasoningEffort, item)
            for item in value
            if isinstance(item, str) and item in allowed
        )
    )


def _capability(
    format: ReasoningFormat,
    levels: tuple[ReasoningEffort, ...],
    source: ReasoningSource,
    default: object = None,
) -> ReasoningCapability:
    return ReasoningCapability(
        format=format,
        levels=levels,
        source=source,
        default=cast(ReasoningEffort, default)
        if isinstance(default, str) and default in levels
        else None,
    )


def provider_capability(
    protocol: ProtocolName, endpoint: str | None, row: dict
) -> ReasoningCapability | None:
    format = official_format(protocol, endpoint)
    if format == "deepseek":
        effort = _object(row.get("effort"))
        if isinstance(effort.get("supported_levels"), list):
            levels = _levels(effort["supported_levels"], _DEEPSEEK_LEVELS)
            return _capability(
                format,
                ("off", *levels) if levels else (),
                "provider",
                effort.get("default_level"),
            )
    elif format == "anthropic":
        capabilities = _object(row.get("capabilities"))
        effort = _object(capabilities.get("effort"))
        thinking_types = _object(_object(capabilities.get("thinking")).get("types"))
        adaptive = _object(thinking_types.get("adaptive"))
        if effort.get("supported") is True and adaptive.get("supported") is True:
            levels = tuple(
                item
                for item in _ANTHROPIC_LEVELS
                if _object(effort.get(item)).get("supported") is True
            )
            return _capability(format, levels, "provider")
    elif allows_generic_reasoning(protocol, endpoint):
        # Compatible routes can declare this exact, supported wire parameter.
        # A generic reasoning flag cannot identify the required request shape.
        reasoning = _object(_object(row.get("capabilities")).get("reasoning"))
        if reasoning.get("parameter") == "reasoning_effort" and isinstance(
            reasoning.get("supported"), bool
        ):
            levels = (
                _levels(reasoning.get("effort"), _OPENAI_LEVELS)
                if reasoning["supported"]
                else ()
            )
            return _capability("openai", levels, "provider", reasoning.get("default"))
    return None


class PublicModelCatalog:
    """Uncredentialed, bounded models.dev fallback for its matching API only."""

    def __init__(self) -> None:
        self._models: dict[str, ReasoningCapability] = {}
        self._expires = 0.0
        self._lock = asyncio.Lock()

    async def capabilities(
        self, protocol: ProtocolName, endpoint: str | None, model_ids: set[str]
    ) -> dict[str, ReasoningCapability]:
        if official_format(protocol, endpoint) != "openai" or not any(
            model.startswith(("gpt-", "o1", "o3", "o4")) for model in model_ids
        ):
            return {}
        if monotonic() >= self._expires:
            async with self._lock:
                if monotonic() >= self._expires:
                    await self._refresh()
        return {
            model: capability
            for model, capability in self._models.items()
            if model in model_ids
        }

    async def _refresh(self) -> None:
        data = bytearray()
        try:
            async with (
                asyncio.timeout(2),
                httpx.AsyncClient(
                    timeout=2, follow_redirects=False, trust_env=False
                ) as client,
                client.stream(
                    "GET", "https://models.dev/experimental/v2.0/providers/openai.json"
                ) as response,
            ):
                response.raise_for_status()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    data.extend(chunk)
                    if len(data) > 2 * 1024 * 1024:
                        raise ValueError("oversized model shard")
            document = _object(json.loads(data))
            if document.get("id") != "openai":
                raise ValueError("unexpected model shard")
            models = {}
            target = _DEFAULT_ENDPOINTS["openai"]
            for model_id, item in _object(document.get("models")).items():
                if not isinstance(item, dict) or item.get("type", "chat") != "chat":
                    continue
                api = _object(item.get("api")).get("chat-completions")
                if (
                    not isinstance(api, dict)
                    or str(api.get("base_url") or target).rstrip("/") != target
                ):
                    continue
                reasoning = _object(_object(item.get("capabilities")).get("reasoning"))
                if reasoning.get("supported") is not True:
                    continue
                levels = _levels(reasoning.get("effort"), _OPENAI_LEVELS)
                default = _object(reasoning.get("default"))
                if levels:
                    models[model_id] = _capability(
                        "openai",
                        levels,
                        "catalog",
                        default.get("value")
                        if default.get("type") == "effort"
                        else None,
                    )
            self._models = models
        except (TimeoutError, httpx.HTTPError, ValueError, RecursionError):
            self._expires = monotonic() + 300
        else:
            self._expires = monotonic() + 3600
