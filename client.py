import asyncio
import math
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
import datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from vinted_scraper import AsyncVintedWrapper

ACCEPT_ENCODINGS = ("gzip", "deflate", "br", "zstd")


def search_params(pairs: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    """Preserve repeated Vinted filters when passing them to HTTPX."""
    params = defaultdict(list)
    for name, value in pairs:
        params[name].append(value)
    return dict(params)


class VintedDenied(Exception):
    def __init__(self, stage: str, response: httpx.Response):
        detail = f"Vinted denied {stage} (HTTP 403)"
        if response.headers.get("cf-mitigated") == "challenge":
            detail += " due to a Cloudflare challenge"
        super().__init__(detail)


class RateLimited(Exception):
    def __init__(self, seconds: int):
        self.seconds = seconds


def retry_delay(value: str | None) -> int:
    """Parse Retry-After (seconds or HTTP date), backing off on missing/bad values."""
    if value:
        try:
            if value.isascii() and value.isdecimal():
                digits = value.lstrip("0") or "0"
                return int(digits) if len(digits) <= 10 else 30
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:  # HTTP asctime dates are implicitly GMT.
                date = date.replace(tzinfo=datetime.UTC)
            return max(0, math.ceil(date.timestamp() - time.time()))
        except (ValueError, OverflowError, OSError):
            pass
    return 30


Operation = Callable[[AsyncVintedWrapper], Awaitable[dict[str, Any]]]


class Marketplace:
    def __init__(self, url: str, transport: httpx.AsyncBaseTransport | None = None):
        self._refresh_task: asyncio.Task[None] | None = None
        self._session_denial: VintedDenied | None = None
        self._retry_at = 0.0
        self.client = AsyncVintedWrapper(url, config={
            "transport": transport,
            "event_hooks": {
                "request": [self._before_request],
                "response": [self._check_response],
            },
        })

    def _check_limit(self) -> None:
        remaining = self._retry_at - time.monotonic()
        if remaining > 0:
            raise RateLimited(math.ceil(remaining))

    async def _before_request(self, request: httpx.Request) -> None:
        # A concurrent 429 can arrive during refresh, redirects or internal retries.
        self._check_limit()
        # Override the scraper's explicit headers as well as HTTPX defaults.
        request.headers["Accept-Encoding"] = ", ".join(ACCEPT_ENCODINGS)

    async def _check_response(self, response: httpx.Response) -> None:
        # Intercept before the scraper retries or discards the response headers.
        if response.status_code == 429:
            delay = retry_delay(response.headers.get("Retry-After"))
            now = time.monotonic()
            self._retry_at = max(self._retry_at, now + delay)
            raise RateLimited(math.ceil(self._retry_at - now))
        if response.is_success:
            for encoding in response.headers.get_list("Content-Encoding", split_commas=True):
                if encoding and encoding.lower() not in (*ACCEPT_ENCODINGS, "identity"):
                    raise httpx.DecodingError("Unsupported Vinted content encoding")

        # Leave landing-page retries to the scraper, including transient denials.
        if asyncio.current_task() is self._refresh_task:
            self._session_denial = (
                VintedDenied("session setup", response) if response.status_code == 403 else None
            )
            return
        if response.status_code == 403:
            is_catalog = response.request.url.host.startswith("api.")
            stage = "the catalog search" if is_catalog else "the resource request"
            raise VintedDenied(stage, response)
        if response.status_code in (401, 404):
            response.raise_for_status()

    async def _refresh(self) -> None:
        self._session_denial = None
        try:
            async with asyncio.timeout(30):
                await self.client.refresh_session()
        except RuntimeError as exc:
            if self._session_denial:
                raise self._session_denial from exc
            raise

    async def _shared_refresh(self) -> None:
        self._check_limit()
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
        self._check_limit()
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
