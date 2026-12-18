import unittest
from unittest.mock import AsyncMock, patch

import httpx

from client import Marketplace


class HookTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.send = AsyncMock()
        # Run our configured hooks on synthetic HTTP exchanges, without Vinted.
        with patch("client.AsyncVintedWrapper", autospec=True) as factory:
            self.market = Marketplace("https://www.vinted.gr")
        self.http = await self.enterAsyncContext(httpx.AsyncClient(
            base_url="https://example.org", transport=httpx.MockTransport(self.send),
            event_hooks=factory.call_args.kwargs["config"]["event_hooks"],
        ))

    async def test_only_supported_encodings_are_negotiated(self):
        self.send.side_effect = [
            httpx.Response(200, headers={"Content-Encoding": "gzip,"}),
            httpx.Response(200, headers={"Content-Encoding": "zstd"}),
        ]
        response = await self.http.get("/", headers={"Accept-Encoding": "gzip, zstd"})
        self.assertEqual(response.request.headers["Accept-Encoding"], "gzip, deflate, br")
        with self.assertRaises(httpx.DecodingError):
            await self.http.get("/")
