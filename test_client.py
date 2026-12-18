import asyncio
import unittest
from typing import Never
from unittest.mock import AsyncMock, patch

import httpx

from client import Marketplace


class MarketplaceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        with patch("client.AsyncVintedWrapper", autospec=True) as factory:
            self.market = Marketplace("https://www.vinted.gr")
        self.scraper = factory.return_value
        self.scraper.session = None
        self.scraper.refresh_session.side_effect = self.refresh
        self.addAsyncCleanup(self.market.stop_refresh)

    async def refresh(self):
        self.scraper.session = object()

    async def test_request_cancellation_preserves_shared_refresh(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def refresh():
            started.set()
            await release.wait()
            await self.refresh()

        self.scraper.refresh_session.side_effect = refresh
        async with asyncio.timeout(3):
            caller = asyncio.create_task(self.market.connect())
            await started.wait()
            caller.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await caller
            release.set()
            await self.market.connect()
        self.scraper.refresh_session.assert_awaited_once()

    async def test_concurrent_and_late_401_share_one_refresh(self):
        old = self.scraper.session = object()
        sent = asyncio.Barrier(3)
        retried = asyncio.Event()

        async def operation(client, late=False):
            if client.session is old:
                await sent.wait()
                if late:
                    await retried.wait()
                unauthorized()
            retried.set()
            return {"ok": True}

        async with asyncio.timeout(3):
            results = await asyncio.gather(
                self.market.request(operation), self.market.request(operation),
                self.market.request(lambda client: operation(client, late=True)),
            )
        self.assertEqual(results, [{"ok": True}] * 3)
        self.scraper.refresh_session.assert_awaited_once()

    async def test_failed_refresh_does_not_block_healthy_requests(self):
        self.scraper.session = object()
        refreshing = asyncio.Event()
        release = asyncio.Event()
        sent = asyncio.Barrier(2)

        async def refresh():
            refreshing.set()
            await release.wait()
            raise httpx.ConnectError("unavailable")

        async def expired(client):
            await sent.wait()
            unauthorized()

        self.scraper.refresh_session.side_effect = refresh
        self.scraper.search.return_value = {"items": []}
        async with asyncio.timeout(3), asyncio.TaskGroup() as group:
            async def profile():
                with self.assertRaises(httpx.ConnectError):
                    await self.market.request(expired)

            group.create_task(profile())
            group.create_task(profile())
            await refreshing.wait()
            result = await self.market.request(lambda client: client.search())
            self.assertEqual(result, {"items": []})
            release.set()
        self.scraper.refresh_session.assert_awaited_once()


def unauthorized() -> Never:
    request = httpx.Request("GET", "https://example.org")
    raise httpx.HTTPStatusError("expired", request=request, response=httpx.Response(401))


class HookTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.send = AsyncMock()
        # Run our configured hooks on synthetic HTTP exchanges, without Vinted.
        with patch("client.AsyncVintedWrapper", autospec=True) as factory:
            self.market = Marketplace("https://www.vinted.gr")
        self.scraper = factory.return_value
        self.scraper.session = object()
        self.addAsyncCleanup(self.market.stop_refresh)
        self.http = await self.enterAsyncContext(httpx.AsyncClient(
            base_url="https://example.org", transport=httpx.MockTransport(self.send),
            event_hooks=factory.call_args.kwargs["config"]["event_hooks"],
        ))

    async def operation(self, client):
        await self.http.get("/")
        return {}

    async def test_only_supported_encodings_are_negotiated(self):
        self.send.side_effect = [
            httpx.Response(200, headers={"Content-Encoding": "gzip,"}),
            httpx.Response(200, headers={"Content-Encoding": "zstd"}),
        ]
        response = await self.http.get("/", headers={"Accept-Encoding": "gzip, zstd"})
        self.assertEqual(response.request.headers["Accept-Encoding"], "gzip, deflate, br")
        with self.assertRaises(httpx.DecodingError):
            await self.http.get("/")

    async def test_401_retries_once(self):
        self.send.side_effect = lambda request: httpx.Response(401)
        with self.assertRaises(httpx.HTTPStatusError):
            await self.market.request(self.operation)
        self.assertEqual(self.send.await_count, 2)
