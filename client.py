import asyncio
from collections import defaultdict
from collections.abc import Iterable

import httpx
from vinted_scraper import AsyncVintedWrapper

ACCEPT_ENCODINGS = ("gzip", "deflate", "br")


def search_params(pairs: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    """Preserve repeated Vinted filters when passing them to HTTPX."""
    params = defaultdict(list)
    for name, value in pairs:
        params[name].append(value)
    return dict(params)


class Marketplace:
    def __init__(self, url: str, transport: httpx.AsyncBaseTransport | None = None):
        self._lock = asyncio.Lock()
        self.client = AsyncVintedWrapper(url, config={
            "transport": transport,
            "event_hooks": {
                "request": [self._before_request],
                "response": [self._check_response],
            },
        })

    async def _before_request(self, request: httpx.Request) -> None:
        # Override the scraper's explicit headers as well as HTTPX defaults.
        request.headers["Accept-Encoding"] = ", ".join(ACCEPT_ENCODINGS)

    async def _check_response(self, response: httpx.Response) -> None:
        if response.is_success:
            for encoding in response.headers.get_list("Content-Encoding", split_commas=True):
                if encoding and encoding.lower() not in (*ACCEPT_ENCODINGS, "identity"):
                    raise httpx.DecodingError("Unsupported Vinted content encoding")

    async def connect(self) -> AsyncVintedWrapper:
        # Keep startup independent of Vinted and share the first session fetch.
        async with self._lock:
            if self.client.session is None:
                await self.client.refresh_session()
        return self.client
