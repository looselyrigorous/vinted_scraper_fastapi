# Vinted Scraper API

An asynchronous FastAPI wrapper around [Giglium/vinted_scraper](https://github.com/Giglium/vinted_scraper).
Requires uv and Python 3.11 or newer.

```sh
uv sync
uv run uvicorn main:app --reload
```

Open [the interactive docs](http://127.0.0.1:8000/docs). Prefix any route with the
marketplace domain suffix to select a market per request.

```sh
curl 'http://127.0.0.1:8000/gr/items?search_text=reading+glasses'
curl 'http://127.0.0.1:8000/co.uk/items/42'
curl 'http://127.0.0.1:8000/fr/users/7'
```

The `tld` dropdown in the docs lists accepted suffixes. Unknown suffixes return 422. Each worker reuses a separate anonymous session per marketplace URL.

Unprefixed routes default to `https://www.vinted.com`. To change that default,
set the URL before startup.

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

Invalid IDs, fields and pagination return 422. Upstream 404 and 429 errors
are forwarded when identified by the scraper. Other upstream errors return
502 and timeouts return 504. The overall request budget for Vinted is 30 seconds.

Run `uv run python -m unittest` to test without contacting Vinted.

## API documentation

`ENABLE_DOCS` controls Swagger UI (`/docs`), ReDoc (`/redoc`) and the OpenAPI
schema (`/openapi.json`). It defaults to `true` locally and `false` in the Docker
image. For production outside Docker, set `ENABLE_DOCS=false` before startup.
When disabled, all three URLs return 404. The API routes remain available.

## Docker

The Dockerfile follows [Astral’s multi-stage example](https://github.com/astral-sh/uv-docker-example/blob/main/multistage.Dockerfile).
It uses BuildKit to cache uv downloads and keeps uv out of the runtime image.
Build and run from the project directory.

To enable documentation, add `-e ENABLE_DOCS=true` before the image name.

```sh
docker build -t vinted-scraper-api .
docker run --rm -p 127.0.0.1:8000:8000 vinted-scraper-api
```

To change the default market,
add `-e VINTED_BASE_URL=https://www.vinted.fr` before the image name.
