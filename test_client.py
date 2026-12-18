import asyncio
import unittest
from typing import Never
from unittest.mock import AsyncMock, patch

import httpx

from client import Marketplace, RateLimited, retry_delay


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
        self.clock = self.enterContext(patch("client.time"))
        self.clock.monotonic.return_value = 100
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
            httpx.Response(200, headers={"Content-Encoding": "unknown"}),
        ]
        response = await self.http.get("/", headers={"Accept-Encoding": "gzip, zstd"})
        self.assertEqual(response.request.headers["Accept-Encoding"], "gzip, deflate, br, zstd")
        with self.assertRaises(httpx.DecodingError):
            await self.http.get("/")

    async def test_401_retries_once_and_404_never_retries(self):
        for status, attempts in ((401, 2), (404, 1)):
            self.send.reset_mock()
            self.send.side_effect = lambda request: httpx.Response(status)
            with self.assertRaises(httpx.HTTPStatusError) as raised:
                await self.market.request(self.operation)
            self.assertEqual(raised.exception.response.status_code, status)
            self.assertEqual(self.send.await_count, attempts)

    async def test_session_setup_handles_its_own_http_errors(self):
        async def refresh():
            await self.http.get("/")

        self.scraper.session = None
        self.send.return_value = httpx.Response(404)
        self.scraper.refresh_session.side_effect = refresh
        await self.market.connect()

    async def test_marketplace_cooldown_expires(self):
        self.scraper.session = None
        self.send.side_effect = [
            httpx.Response(429, headers={"Retry-After": "60"}), httpx.Response(200)
        ]

        async def refresh():
            await self.http.get("/")
            self.scraper.session = object()

        self.scraper.refresh_session.side_effect = refresh
        for now, remaining in ((100, 60), (120, 40), (159.9, 1)):
            self.clock.monotonic.return_value = now
            with self.assertRaises(RateLimited) as error:
                await self.market.connect()
            self.assertEqual(error.exception.seconds, remaining)
        self.send.assert_awaited_once()
        with patch("client.AsyncVintedWrapper", autospec=True):
            await Marketplace("https://www.vinted.fr").connect()
        self.clock.monotonic.return_value = 160
        await self.market.connect()
        self.assertEqual(self.send.await_count, 2)

    async def test_shorter_rate_limit_does_not_shorten_active_cooldown(self):
        both_sent = asyncio.Barrier(2)
        limited = asyncio.Event()

        async def respond(request):
            await both_sent.wait()
            delay = request.url.path.strip("/")
            if delay == "5":
                await limited.wait()
            return httpx.Response(429, headers={"Retry-After": delay})

        async def request(delay):
            with self.assertRaises(RateLimited):
                await self.http.get(f"/{delay}")
            limited.set()

        self.send.side_effect = respond
        async with asyncio.timeout(3):
            await asyncio.gather(request(60), request(5))
        self.clock.monotonic.return_value = 110
        with self.assertRaises(RateLimited) as error:
            await self.market.connect()
        self.assertEqual(error.exception.seconds, 50)

    async def test_rate_limit_prevents_retry_after_session_refresh(self):
        async def refresh():
            with self.assertRaises(RateLimited):
                await self.http.get("/limit")
            self.scraper.session = object()

        self.send.side_effect = [httpx.Response(401), httpx.Response(429)]
        self.scraper.refresh_session.side_effect = refresh
        with self.assertRaises(RateLimited):
            await self.market.request(self.operation)
        self.assertEqual(self.send.await_count, 2)

    def test_retry_after_parsing(self):
        self.clock.time.return_value = 0
        self.assertEqual(retry_delay("Thu, 01 Jan 1970 00:01:00 GMT"), 60)
        self.assertEqual(retry_delay("Thu Jan  1 00:01:00 1970"), 60)
        self.assertEqual(retry_delay("invalid"), 30)
        self.assertEqual(retry_delay("00000000005"), 5)
        self.assertEqual(retry_delay("00000000000"), 0)
