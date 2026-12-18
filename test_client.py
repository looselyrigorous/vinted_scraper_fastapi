import asyncio
import unittest

import httpx
from vinted_scraper import AsyncVintedWrapper, OgField

from client import Marketplace, search_params


class MarketplaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_and_requests(self):
        requests = []

        def respond(request):
            requests.append(request)
            if request.url.path == "/":
                return httpx.Response(200, headers={
                    "Set-Cookie": "access_token_web=test",
                    "X-Anon-Id": "anonymous",
                }, text='<html lang="en-US">')
            if request.url.path == "/items/42":
                return httpx.Response(200, text=(
                    '<head><meta property="og:description" content="Hat - Blue"></head>'
                ))
            return httpx.Response(200, json={"ok": True})

        config = {"transport": httpx.MockTransport(respond)}
        async with AsyncVintedWrapper("https://www.vinted.com", config=config) as client:
            market = Marketplace(client)
            await asyncio.gather(market.connect(), market.connect())
            self.assertEqual(len(requests), 1)
            filters = [("brand_ids[]", "1"), ("brand_ids[]", "2")]
            await client.search(search_params(filters))
            self.assertEqual(requests[-1].url.params.multi_items(), filters)
            result = await client.item("42", [OgField.TITLE])
            self.assertEqual(result, {"id": "42", "title": "Hat"})
            await client.get_user("7")
            self.assertEqual(requests[-1].url.path, "/api/v2/users/7")
