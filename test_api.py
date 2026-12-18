import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from vinted_scraper import AsyncVintedWrapper

from main import app, create_app


class DocsTests(unittest.IsolatedAsyncioTestCase):
    async def test_docs_setting(self):
        for value, expected in ((None, 200), ("false", 404), ("true", 200)):
            with self.subTest(value=value), patch.dict(os.environ):
                if value is None:
                    os.environ.pop("ENABLE_DOCS", None)
                else:
                    os.environ["ENABLE_DOCS"] = value
                transport = httpx.ASGITransport(app=create_app())
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
                    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
                        self.assertEqual((await api.get(path)).status_code, expected, path)
                    self.assertEqual((await api.get("/items?page=0")).status_code, 422)


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ))
        self.client = AsyncMock(spec=AsyncVintedWrapper)
        self.connect = self.enterContext(patch("main.Marketplace.connect", return_value=self.client))

    async def test_search(self):
        payload = {"items": [{"id": 42}], "pagination": {"current_page": 2}}
        self.client.search.return_value = payload
        response = await self.api.get("/items?search_text=hat&page=2&brand_ids[]=1&brand_ids[]=2")
        self.assertEqual(response.json(), payload)
        self.client.search.assert_awaited_once_with({
            "search_text": ["hat"], "page": ["2"], "brand_ids[]": ["1", "2"]
        })

    async def test_item_and_user(self):
        self.client.item.return_value = {"id": "42", "title": "Hat"}
        response = await self.api.get("/items/42?fields=title&fields=image")
        self.assertEqual(response.json()["title"], "Hat")
        self.client.item.assert_awaited_once_with("42", ["title", "image"])
        for name in self.client.item.await_args.args[1]:
            self.assertIs(type(name), str)
        self.client.get_user.return_value = {"user": {"id": 7}}
        self.assertEqual((await self.api.get("/users/7")).json(), {"user": {"id": 7}})
        self.client.get_user.assert_awaited_once_with("7")

    async def test_invalid_queries(self):
        for path in ("/items?page=0", "/items/1?fields=bad", "/items/-1", "/users/foo"):
            with self.subTest(path=path):
                self.assertEqual((await self.api.get(path)).status_code, 422)
        self.connect.assert_not_awaited()

    async def test_upstream_errors(self):
        for error, status in (
            (RuntimeError("error code: 404"), 404),
            (RuntimeError("error code: 429"), 429),
            (RuntimeError("private upstream error"), 502),
            (httpx.ReadTimeout("timeout"), 504),
        ):
            with self.subTest(status=status):
                self.client.get_user.side_effect = error
                response = await self.api.get("/users/7")
                self.assertEqual(response.status_code, status)
                self.assertNotIn("private", response.text)

    async def test_market_routes(self):
        self.client.search.return_value = {"items": []}
        self.client.item.return_value = {"id": "42"}
        self.client.get_user.return_value = {"id": "7"}
        response = await self.api.get("/gr/items?search_text=hp+pro+mini+g9")
        self.assertEqual(response.status_code, 200)
        self.client.search.assert_awaited_once_with({"search_text": ["hp pro mini g9"]})
        greek = app.state.markets["https://www.vinted.gr"]
        self.assertEqual((await self.api.get("/gr/items/42")).status_code, 200)
        self.assertIs(app.state.markets["https://www.vinted.gr"], greek)
        self.assertEqual((await self.api.get("/co.uk/users/7")).status_code, 200)
        self.assertIsNot(app.state.markets["https://www.vinted.co.uk"].client, greek.client)

    async def test_unknown_suffix(self):
        response = await self.api.get("/com.example.org/items")
        self.assertEqual(response.status_code, 422)
        self.connect.assert_not_awaited()
        self.assertFalse(app.state.markets)
