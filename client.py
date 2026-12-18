import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

import httpx
from vinted_scraper import AsyncVintedWrapper

ACCEPT_ENCODINGS = ("gzip", "deflate", "br")


def search_params(pairs: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    """Preserve repeated Vinted filters when passing them to HTTPX."""
    params = defaultdict(list)
    for name, value in pairs:
        params[name].append(value)
    return dict(params)


Operation = Callable[[AsyncVintedWrapper], Awaitable[dict[str, Any]]]


class Marketplace:
    def __init__(self, url: str, transport: httpx.AsyncBaseTransport | None = None):
        self._refresh_task: asyncio.Task[None] | None = None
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

        # Leave landing-page retries to the scraper, including transient denials.
        if asyncio.current_task() is self._refresh_task:
            return
        if response.status_code == 401:
            response.raise_for_status()

    async def _refresh(self) -> None:
        async with asyncio.timeout(30):
            await self.client.refresh_session()

    async def _shared_refresh(self) -> None:
        # No await between checking and publishing the task on this worker's loop.
        if self._refresh_task is None or self._refresh_task.done():
            self._refresh_task = asyncio.create_task(self._refresh())
            self._refresh_task.add_done_callback(self._refresh_done)
        # One caller timing out must not cancel the refresh for other waiters.
        await asyncio.shield(self._refresh_task)

    def _refresh_done(self, task: asyncio.Task[None]) -> None:
        if self._refresh_task is task:
            self._refresh_task = None
        if not task.cancelled():
            task.exception()  # Observe failures even if all callers timed out.

    async def stop_refresh(self) -> None:
        task = self._refresh_task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def connect(self) -> AsyncVintedWrapper:
        if self.client.session is None:
            await self._shared_refresh()
        return self.client

    async def request(self, operation: Operation) -> dict[str, Any]:
        client = await self.connect()
        session = self.client.session
        try:
            return await operation(client)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 401:
                raise

        # A concurrent request may already have replaced the rejected session.
        if self.client.session is session:
            await self._shared_refresh()
        return await operation(client)
