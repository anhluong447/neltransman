"""Remote manga catalog adapters."""

from nelmantrans.infrastructure.catalog.mangadex_client import (
    MangaDexApiClient,
    MangaDexClientConfig,
)

__all__ = ["MangaDexApiClient", "MangaDexClientConfig"]
