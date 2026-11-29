from textual.widgets import OptionList

from ..config import ProviderConfig
from ..llm import Provider, new_provider


def provider_options(providers: list[ProviderConfig]) -> OptionList:
    options = OptionList(
        *(f"{provider.name}（{provider.model}）" for provider in providers),
        id="providers",
        markup=False,
    )
    options.highlighted = 0
    return options


def provider_at(providers: list[ProviderConfig], index: int) -> Provider:
    return new_provider(providers[index])
