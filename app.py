"""Adapter for the repository-root evaluation command."""

from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from zhisway.config import ConfigError, ProviderConfig, load
from zhisway.evaluation import evaluate_case
from zhisway.llm import new_provider


def _is_official_deepseek(config: ProviderConfig) -> bool:
    if config.protocol != "openai" or not config.base_url:
        return False
    try:
        url = urlsplit(config.base_url)
        return (
            url.scheme == "https"
            and url.hostname == "api.deepseek.com"
            and url.port in (None, 443)
            and url.username is None
            and url.password is None
            and not url.query
            and not url.fragment
            and url.path in ("", "/", "/v1", "/v1/")
        )
    except ValueError:
        return False


async def answer(case: dict) -> dict:
    """Execute one case. The evaluation CLI calls this adapter serially."""
    try:
        config = load(Path(__file__).resolve().parent / ".zhisway" / "config.yaml")
    except ConfigError:
        return {"passed": False, "reason": "无法加载源码目录的 .zhisway/config.yaml"}

    selected = next(
        (item for item in config.providers if _is_official_deepseek(item)), None
    )
    if selected is None:
        return {"passed": False, "reason": "配置里没有 DeepSeek 官方 HTTPS 端点"}

    provider = new_provider(selected)
    try:
        with TemporaryDirectory(prefix="zhisway-eval-") as directory, chdir(directory):
            report = await evaluate_case(
                case, provider, Path(directory), secrets=(selected.api_key,)
            )
    finally:
        await provider.aclose()
    report["model"] = selected.model
    report["protocol"] = selected.protocol
    return report
