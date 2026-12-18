# Vinted Scraper API

A FastAPI wrapper around [Giglium/vinted_scraper](https://github.com/Giglium/vinted_scraper),
exposing catalog searches, item metadata, and public user profiles over HTTP.

## Quick start

With Python 3.11+ and [uv](https://docs.astral.sh/uv/) installed, run these
commands from the repository root.

```sh
uv sync
uv run uvicorn main:app --reload
```

Once the server is running, open `http://127.0.0.1:8000/docs` in your browser
to explore the endpoints and try requests in Swagger UI.

To search the catalog from another terminal, run

```sh
curl 'http://127.0.0.1:8000/items?search_text=hp+pro+mini+g9'
```

## Choose a marketplace

By default, `/items` searches **vinted.com**. Prefix any item or user route with
the domain suffix to choose a marketplace for that request. The `tld` dropdown
in Swagger UI lists all supported suffixes.

```sh
curl 'http://127.0.0.1:8000/gr/items?search_text=reading+glasses&page=1&per_page=20'
curl 'http://127.0.0.1:8000/co.uk/items/42?fields=title&fields=image'
curl 'http://127.0.0.1:8000/fr/users/7'
```

## Endpoints

| GET route          | Returns                                                        |
| ------------------ | -------------------------------------------------------------- |
| `/items`           | Vinted's catalog response, including pagination when available |
| `/items/{item_id}` | Item ID and public metadata from the listing page              |
| `/users/{user_id}` | Vinted's public profile response                               |

**Search** accepts `search_text`, `page`, `per_page`, and `order` (for example,
`newest_first`). The API forwards additional filters and preserves repeated
query parameters. Both pagination values must be positive integers.

**Item metadata** includes all available fields by default. Repeat `fields`
to select any combination of `title`, `description`, `url`, and `image`.
A page without metadata can return just the item ID.

## Configuration

Set environment variables before starting the server.

| Variable          | Default                           | Purpose                                                            |
| ----------------- | --------------------------------- | ------------------------------------------------------------------ |
| `VINTED_BASE_URL` | `https://www.vinted.com`          | Marketplace for unprefixed routes                                  |
| `ENABLE_DOCS`     | `true` locally, `false` in Docker | Enable Swagger UI (`/docs`), ReDoc (`/redoc`), and `/openapi.json` |

### Docker

Run the published Linux amd64 image with docs enabled.

```sh
docker run --rm --pull=always -p 127.0.0.1:8000:8000 \
  -e ENABLE_DOCS=true \
  ghcr.io/looselyrigorous/vinted_scrapper_fastapi:latest
```

GitHub Actions builds and tests the image before publishing it to GHCR.
Pushes to `main` publish `latest` and `sha-<full-commit-SHA>`. Pushing a Git
tag such as `v1.2.3` publishes that same image tag without moving `latest`.

To build locally and use the Greek marketplace as the default, run

```sh
docker build -t vinted-scraper-api .
docker run --rm -p 127.0.0.1:8000:8000 \
  -e VINTED_BASE_URL=https://www.vinted.gr \
  -e ENABLE_DOCS=true \
  vinted-scraper-api
```

## Troubleshooting

| Status | What to check                                                                                     |
| ------ | ------------------------------------------------------------------------------------------------- |
| 404    | Check the resource ID and marketplace. Documentation URLs also return 404 when docs are disabled. |
| 422    | Check the marketplace suffix, ID, requested fields, and pagination values.                        |
| 429    | Wait for the number of seconds in the `Retry-After` response header.                              |
| 502    | Read the JSON `detail` field for session, access, or decoding errors.                             |
| 504    | Vinted timed out. Each request has a 30-second budget, including session setup.                   |

**Cloudflare challenges** can occur during session setup or on a later request,
even when the same search worked earlier. The API reports these as 502 when
Vinted returns a 403 challenge. The scraper cannot complete interactive challenges.

**Sessions and rate limits** are separate for each marketplace and worker.
After a 401, requests sharing an expired session share one refresh and retry
once each. After a 429, the worker pauses requests to that marketplace for
Vinted's `Retry-After` interval, falling back to 30 seconds if missing or invalid.

## Tests

Run the test suite without contacting Vinted.

```sh
uv run python -m unittest
```

## License

[MIT](LICENSE)
