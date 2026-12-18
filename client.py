import asyncio
from collections import defaultdict
from collections.abc import Iterable

from vinted_scraper import AsyncVintedWrapper


def search_params(pairs: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    """Preserve repeated Vinted filters when passing them to HTTPX."""
    params = defaultdict(list)
    for name, value in pairs:
        params[name].append(value)
    return dict(params)


class Marketplace:
    def __init__(self, client: AsyncVintedWrapper):
        self.client = client
        self._lock = asyncio.Lock()

    async def connect(self) -> AsyncVintedWrapper:
        # Keep startup independent of Vinted and share the first session fetch.
        async with self._lock:
            if self.client.session is None:
                await self.client.refresh_session()
        return self.client
