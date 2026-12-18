# Vinted Scraper API

An asynchronous FastAPI wrapper around [Giglium/vinted_scraper](https://github.com/Giglium/vinted_scraper).
Requires uv and Python 3.11 or newer.

```sh
uv sync
uv run uvicorn main:app --reload
```

The local testing URL should be `http://127.0.0.1:8000` unless that port
is already taken. Docs are at `$URL/docs` and `$URL/redoc`. Prefix any route
with the marketplace domain suffix to select a market per request.

```sh
curl 'http://127.0.0.1:8000/gr/items?search_text=reading+glasses'
curl 'http://127.0.0.1:8000/co.uk/items/42'
curl 'http://127.0.0.1:8000/fr/users/7'
```

The `tld` dropdown in the docs lists accepted suffixes. Unknown suffixes return 422.
Each worker reuses a separate anonymous session per marketplace URL.

Unprefixed routes default to `https://www.vinted.com`. To change that default,
set `VINTED_BASE_URL` before startup.

```sh
VINTED_BASE_URL=https://www.vinted.fr uv run uvicorn main:app
```

| GET route                                                      | Result                                                   |
| -------------------------------------------------------------- | -------------------------------------------------------- |
| `/items?search_text=hat&page=1&per_page=20&order=newest_first` | Raw catalog response including available pagination data |
| `/items/42?fields=title&fields=image`                          | Item ID and selected public page metadata                |
| `/users/7`                                                     | Raw profile response                                     |

Search passes through additional Vinted query parameters, including repeated
filters. Omit `fields` to request all available item metadata (`title`,
`description`, `url`, `image`). Pages without metadata can return only the ID.

Invalid IDs, fields and pagination return 422. A missing resource returns 404.
If session setup fails after retries, the API returns 502. When Vinted returns
429, the API returns 429 and the worker pauses requests to that
marketplace for the upstream `Retry-After` interval (30 seconds if missing or
invalid). During that interval the API returns 429 with the remaining wait
in seconds. Other marketplaces remain available.

After a 401, concurrent requests sharing the same expired session reuse one
successful refresh. Each request retries once. Other upstream errors return
502 and timeouts return 504. The overall request budget for Vinted is 30 seconds.

Run `uv run python -m unittest` to test without contacting Vinted.

## API documentation

`ENABLE_DOCS` controls Swagger UI (`/docs`), ReDoc (`/redoc`) and the OpenAPI
schema (`/openapi.json`). It defaults to `true` locally and `false` in the Docker
image. For production outside Docker, set `ENABLE_DOCS=false` before startup.
When disabled, all three URLs return 404. The API routes remain available.

## Liveness

`GET /health` returns HTTP 200 with `{"status":"ok"}` when the API responds.

## Docker

```sh
docker build -t vinted-scraper-api .
docker run --rm -p 127.0.0.1:8000:8000 vinted-scraper-api
docker run -p 8000:8000 \
  -e VINTED_BASE_URL=https://www.vinted.gr \
  -e ENABLE_DOCS=true \
  vinted-scraper-api
```

## License

[MIT](LICENSE)
