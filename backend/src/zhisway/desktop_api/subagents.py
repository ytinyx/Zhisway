from collections.abc import Sequence
from pathlib import Path

from ..config import ProviderConfig
from ..subagent.catalog import Catalog


def load_subagent_catalog(root: Path, providers: Sequence[ProviderConfig]) -> Catalog:
    return Catalog.load(
        root,
        model_names={
            name for provider in providers for name in (provider.name, provider.model)
        },
        quiet=True,
    )
