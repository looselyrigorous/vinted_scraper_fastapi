import asyncio
import os
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Path, Query, Request
from vinted_scraper import OgField
from vinted_scraper.utils import site_base_url

from client import Marketplace, Operation, RateLimited, VintedDenied, search_params


# Restrict outbound hosts to the markets in vinted-scraper 5.2's locale map.
Suffix = Literal[
    "at", "be", "co.uk", "com", "cz", "de", "dk", "ee", "es", "fi", "fr",
    "gr", "hr", "hu", "ie", "it", "lt", "lu", "nl", "pl", "pt", "ro", "se",
    "si", "sk",
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    default = os.getenv("VINTED_BASE_URL", "https://www.vinted.com")
    app.state.default_url = site_base_url(default.strip().lower().rstrip("/"))
    app.state.markets = {}
    async with AsyncExitStack() as stack:
        app.state.stack = stack
        app.state.lock = asyncio.Lock()
        yield


async def select_market(request: Request, tld: Suffix) -> None:
    request.state.market_url = f"https://www.vinted.{tld}"


async def marketplace(request: Request) -> Marketplace:
    state = request.app.state
    url = getattr(request.state, "market_url", state.default_url)
    async with state.lock:
        if url not in state.markets:
            market = Marketplace(url)
            await state.stack.enter_async_context(market.client)
            state.stack.push_async_callback(market.stop_refresh)
            state.markets[url] = market
        return state.markets[url]


router = APIRouter()
RecordId = Annotated[str, Path(pattern=r"^[1-9][0-9]*$")]


async def upstream(request: Request, operation: Operation) -> dict[str, Any]:
    try:
        async with asyncio.timeout(30):
            market = await marketplace(request)
            result = await market.request(operation)
            if not isinstance(result, dict):
                raise HTTPException(502, "Unexpected Vinted response")
            return result
    except VintedDenied as exc:
        raise HTTPException(502, str(exc)) from exc
    except RateLimited as exc:
        raise HTTPException(
            429, "Vinted rate limit reached", headers={"Retry-After": str(exc.seconds)}
        ) from exc
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise HTTPException(504, "Vinted timed out") from exc
    except httpx.DecodingError as exc:
        raise HTTPException(502, "Could not decode Vinted response content") from exc
    except (RuntimeError, httpx.HTTPError) as exc:
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
            raise HTTPException(404, "Vinted resource not found") from exc
        raise HTTPException(502, "Vinted request failed") from exc


@router.get("/items")
async def search(
    request: Request,
    search_text: str | None = None,
    page: Annotated[int | None, Query(gt=0)] = None,
    per_page: Annotated[int | None, Query(gt=0)] = None,
    order: str | None = None,
) -> dict[str, Any]:
    """Search the catalog. Additional Vinted filters and repeated keys are forwarded."""
    params = search_params(request.query_params.multi_items())
    return await upstream(request, lambda client: client.search(params))


@router.get("/items/{item_id}")
async def item(
    request: Request,
    item_id: RecordId,
    fields: Annotated[list[OgField] | None, Query()] = None,
) -> dict[str, Any]:
    """Read public item metadata. Repeat fields to select multiple values."""
    names = [field.value for field in fields] if fields is not None else None
    return await upstream(request, lambda client: client.item(item_id, names))


@router.get("/users/{user_id}")
async def user(request: Request, user_id: RecordId) -> dict[str, Any]:
    """Fetch a public user profile."""
    return await upstream(request, lambda client: client.get_user(user_id))


def create_app() -> FastAPI:
    enable_docs = os.getenv("ENABLE_DOCS", "true").strip().lower() == "true"
    app = FastAPI(
        title="Vinted Scraper API",
        description=(
            "A FastAPI wrapper around [Giglium/vinted_scraper](https://github.com/Giglium/vinted_scraper), "
            "exposing catalog searches, item metadata, and public user profiles over HTTP."
        ),
        lifespan=lifespan,
        openapi_url="/openapi.json" if enable_docs else None,
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(router)
    app.include_router(router, prefix="/{tld}", dependencies=[Depends(select_market)])
    return app


app = create_app()
