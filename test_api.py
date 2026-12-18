import asyncio
import os
import unittest
from contextlib import asynccontextmanager
from unittest.mock import MagicMock, call, patch

import httpx
from vinted_scraper import AsyncVintedWrapper

from client import RateLimited
from main import create_app


@asynccontextmanager
async def api_session():
    app = create_app()
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as api:
        yield api


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, VINTED_BASE_URL="https://vinted.gr"))
        self.factory = self.enterContext(patch("client.AsyncVintedWrapper", autospec=True))
        self.scraper = self.factory.return_value
        self.scraper.session = None
        self.api = await self.enterAsyncContext(api_session())

    async def test_docs_respect_environment_setting(self):
        for value, expected in ((None, 200), ("false", 404), ("true", 200)):
            with self.subTest(value=value), patch.dict(os.environ):
                if value is None:
                    os.environ.pop("ENABLE_DOCS", None)
                else:
                    os.environ["ENABLE_DOCS"] = value
                async with api_session() as api:
                    for path in ("/docs", "/redoc", "/openapi.json"):
                        self.assertEqual((await api.get(path)).status_code, expected, path)
                    self.assertEqual((await api.get("/items?page=0")).status_code, 422)

    async def test_health_does_not_contact_vinted(self):
        response = await self.api.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.factory.assert_not_called()

    async def test_invalid_input_is_rejected_before_upstream_calls(self):
        for path in (
            "/items?page=0", "/items?per_page=0", "/items/1?fields=bad",
            "/items/-1", "/users/foo", "/com.example.org/items",
        ):
            with self.subTest(path=path):
                self.assertEqual((await self.api.get(path)).status_code, 422)
        self.factory.assert_not_called()

    async def test_search_forwards_repeated_filters(self):
        payload = {"items": [{"id": 42}], "pagination": {"current_page": 2}}
        self.scraper.search.return_value = payload
        response = await self.api.get("/items?search_text=hp+pro&page=2&brand_ids[]=1&brand_ids[]=2")
        self.assertEqual(response.json(), payload)
        self.scraper.search.assert_awaited_once_with({
            "search_text": ["hp pro"], "page": ["2"], "brand_ids[]": ["1", "2"]
        })

    async def test_item_fields_are_optional_and_forwarded_as_strings(self):
        self.scraper.item.return_value = {"id": "42"}
        for path in ("/items/42", "/gr/items/42?fields=title&fields=image"):
            self.assertEqual((await self.api.get(path)).json(), {"id": "42"})
        calls = self.scraper.item.await_args_list
        self.assertEqual(calls, [call("42", None), call("42", ["title", "image"])])
        self.assertTrue(all(type(field) is str for field in calls[1].args[1]))

    async def test_equivalent_marketplaces_share_a_client(self):
        uk = MagicMock(spec=AsyncVintedWrapper)
        self.factory.side_effect = [self.scraper, uk]
        self.scraper.get_user.return_value = {"market": "gr"}
        uk.get_user.return_value = {"market": "co.uk"}
        for prefix, market in (("", "gr"), ("/co.uk", "co.uk"), ("/gr", "gr")):
            response = await self.api.get(f"{prefix}/users/7")
            self.assertEqual(response.json(), {"market": market})
        uk.get_user.assert_awaited_once_with("7")
        self.assertEqual([c.args[0] for c in self.factory.call_args_list],
                         ["https://www.vinted.gr", "https://www.vinted.co.uk"])

    async def test_session_denial_reports_only_the_final_attempt(self):
        async def refresh():
            check = self.factory.call_args.kwargs["config"]["event_hooks"]["response"][0]
            await check(httpx.Response(403, headers={"cf-mitigated": "challenge"}))
            await check(final)
            raise RuntimeError("private")

        self.scraper.refresh_session.side_effect = refresh
        for final, detail in (
            (httpx.Response(403, headers={"cf-mitigated": "challenge"}),
             "Vinted denied session setup (HTTP 403) due to a Cloudflare challenge"),
            (httpx.Response(403), "Vinted denied session setup (HTTP 403)"),
            (httpx.Response(500), "Vinted request failed"),
        ):
            response = await self.api.get("/de/items")
            self.assertEqual(response.status_code, 502)
            self.assertEqual(response.json(), {"detail": detail})
        self.scraper.search.assert_not_awaited()

    async def test_catalog_challenge_and_decoding_failure_are_distinct(self):
        async def challenge(params):
            check = self.factory.call_args.kwargs["config"]["event_hooks"]["response"][0]
            await check(httpx.Response(
                403, headers={"cf-mitigated": "challenge"},
                request=httpx.Request("GET", "https://api.vinted.com/svc-catalogue/items"),
            ))

        self.scraper.search.side_effect = challenge
        response = await self.api.get("/com/items")
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json(), {
            "detail": "Vinted denied the catalog search (HTTP 403) due to a Cloudflare challenge"
        })

        self.scraper.search.side_effect = httpx.DecodingError("private")
        response = await self.api.get("/com/items")
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json(), {"detail": "Could not decode Vinted response content"})

    async def test_upstream_errors_are_translated_to_http_responses(self):
        missing = httpx.Response(404, request=httpx.Request("GET", "https://example.org"))
        for error, status in (
            (httpx.HTTPStatusError("private", request=missing.request, response=missing), 404),
            (RateLimited(12), 429),
            (RuntimeError("private"), 502),
            (httpx.ReadTimeout("private"), 504),
        ):
            with self.subTest(status=status):
                self.scraper.get_user.side_effect = error
                response = await self.api.get("/users/7")
                self.assertEqual(response.status_code, status)
                self.assertNotIn("private", response.text)
                if status == 429:
                    self.assertEqual(response.headers["Retry-After"], "12")
        self.scraper.search.return_value = []
        self.assertEqual((await self.api.get("/items")).status_code, 502)

    async def test_deadline_covers_session_setup_and_search(self):
        # Expire the real deadline from inside the operation it should cover.
        async def expire(*args):
            deadline.reschedule(asyncio.get_running_loop().time())
            await asyncio.sleep(0)
            return {}

        self.scraper.refresh_session.side_effect = expire
        self.scraper.search.side_effect = expire
        for session in (None, object()):
            self.scraper.session = session
            deadline = asyncio.timeout(30)
            with patch("main.asyncio", wraps=asyncio) as clock:
                clock.timeout.return_value = deadline
                response = await self.api.get("/items")
                clock.timeout.assert_called_once_with(30)
            self.assertEqual(response.status_code, 504)

    async def test_shutdown_awaits_refresh_before_closing_client(self):
        started = asyncio.Event()
        events = []

        async def refresh():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                events.append("stopped")

        self.scraper.refresh_session.side_effect = refresh
        self.scraper.__aexit__.side_effect = lambda *args: events.append("closed")
        async with asyncio.timeout(3):
            async with api_session() as api:
                caller = asyncio.create_task(api.get("/items"))
                await started.wait()
                caller.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await caller
                self.assertFalse(events)
            self.assertEqual(events, ["stopped", "closed"])
