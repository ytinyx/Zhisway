from collections.abc import Callable, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from ..config import ProviderConfig
from ..llm import Provider
from .parser import SkillError


@dataclass(frozen=True)
class ForkProfiles:
    available: Sequence[ProviderConfig]
    selected: ProviderConfig
    open_provider: Callable[[ProviderConfig], Provider]

    def resolve(self, wanted: str) -> ProviderConfig:
        matches = [item for item in self.available if wanted in (item.name, item.model)]
        if len(matches) != 1:
            raise SkillError("技能模型配置需要匹配唯一的本机名称或模型 ID")
        return matches[0]


def endpoint(config: ProviderConfig) -> tuple[str, str, int, str]:
    fallback = {
        "openai": "https://api.openai.com/v1",
        "anthropic": "https://api.anthropic.com",
    }
    url = urlsplit(config.base_url or fallback[config.protocol])
    return (
        url.scheme,
        url.hostname or "",
        url.port or (443 if url.scheme == "https" else 80),
        url.path.rstrip("/"),
    )
