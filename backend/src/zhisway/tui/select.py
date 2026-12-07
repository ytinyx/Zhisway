from textual.widgets import OptionList

from ..config import ProviderConfig
from ..llm import Provider, new_provider
from ..llm.call_log import ModelCallLog


def provider_options(providers: list[ProviderConfig]) -> OptionList:
    options = OptionList(
        *(f"{provider.name}（{provider.model}）" for provider in providers),
        id="providers",
        markup=False,
    )
    options.highlighted = 0
    return options


def provider_at(
    providers: list[ProviderConfig], index: int, *, call_log: ModelCallLog | None = None
) -> Provider:
    config = providers[index]
    if call_log is None:
        return new_provider(config)
    return new_provider(config, call_log=call_log)
