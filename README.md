# Motorlane API

A car marketplace backend built with **FastAPI** and **PostgreSQL**. Sellers publish listings with cover photos, and signed-in buyers save the ones they like.

The feature set is deliberately small. The focus is on what matters once a service runs for real: authorization, safe file uploads, database timeouts, health probes, structured logs, metrics, and tests against a real database.

![Python](https://img.shields.io/badge/python-3.12-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17-336791)
![Docker](https://img.shields.io/badge/docker-compose-2496ED)

---

## Contents

- [Features](#features)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [API reference](#api-reference)
- [Engineering decisions](#engineering-decisions)
- [Configuration](#configuration)
- [Observability](#observability)
- [Testing](#testing)
- [Project structure](#project-structure)
- [Known limitations](#known-limitations)

---

## Features

| Area | What it does |
| --- | --- |
| **Auth** | Register, log in, log out. Opaque bearer tokens valid for 24 hours. |
| **Listings** | Paginated CRUD for cars. Only the seller can edit or delete a listing. |
| **Cover photos** | JPEG, PNG or WebP upload, validated, stored in S3, served via 5-minute signed URLs. |
| **Favorites** | Buyers save and remove listings. Both actions are idempotent. |
| **Operations** | Liveness and readiness probes, JSON request logs, Prometheus metrics. |

**Stack:** Python 3.12 · FastAPI · SQLAlchemy 2.0 (async) · PostgreSQL 17 · Alembic · S3 (boto3, Moto locally) · Pillow · Prometheus client · pytest · Playwright · Ruff · uv · Docker Compose

---

## Architecture

```mermaid
flowchart LR
    Web["Web app (localhost:3000)"] -->|"Bearer token"| API["FastAPI"]
    API -->|"async SQLAlchemy"| DB[("PostgreSQL")]
    API -->|"put / delete / presign"| S3[("S3 / Moto")]
    Web -->|"signed URL"| S3
    Prom["Prometheus"] -->|"GET /metrics + token"| API
```

The code is split into feature modules (`auth`, `listings`, `favorites`). Routes handle HTTP concerns, and services hold the business rules: ownership checks, idempotency, storage calls. Alembic owns every schema change.

---

## Quick start

**Prerequisites:** Docker with Compose. For local Python development, also [uv](https://docs.astral.sh/uv/).

### Option A: everything in Docker

```bash
docker compose up --build -d --wait api
curl http://localhost:8000/ready        # {"status":"ok"}
```

Open **http://localhost:8000/docs** for the interactive API.

Compose starts PostgreSQL and Moto, creates the bucket, runs migrations, then starts the API. PostgreSQL is exposed on `localhost:5433`. All ports bind to `127.0.0.1`, and the credentials are for local development only.

### Option B: Python on the host, dependencies in Docker

```bash
docker compose up -d --wait db moto
uv sync --locked
cp -n .env.example .env                                   # first run only
uv run --env-file .env python -m app.listings.storage     # create the bucket (safe to repeat)
uv run --env-file .env alembic upgrade head
uv run --env-file .env uvicorn app.main:app --reload --port 8000 --no-access-log
```

If port 8000 is busy, stop the containerized API first: `docker compose stop api`.

### Try it

```bash
# 1. Register and log in
curl -X POST localhost:8000/auth/register -H 'Content-Type: application/json' \
  -d '{"username":"seller_1","password":"correct-horse"}'

TOKEN=$(curl -s -X POST localhost:8000/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"seller_1","password":"correct-horse"}' | jq -r .token)

# 2. Publish a listing
curl -i -X POST localhost:8000/cars \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"make":"Toyota","model":"Camry","year":2020,"price":18000,"milage":65000}'

# 3. Browse
curl 'localhost:8000/cars?limit=10&offset=0'
```

---

## API reference

🔒 = requires `Authorization: Bearer <token>`.

### Auth

| Method | Path | Result |
| --- | --- | --- |
| POST | `/auth/register` | `201`. `409` if the username is taken. |
| POST | `/auth/login` | `200` with `{token, id, username}`. `401` on bad credentials. |
| GET | `/auth/me` 🔒 | Current user. |
| POST | `/auth/logout` 🔒 | `204`. Revokes the token. |

Usernames are 3–80 characters (letters, digits, `_`) and case-insensitive. Passwords are 8–128 characters.

### Listings

| Method | Path | Result |
| --- | --- | --- |
| GET | `/cars?limit=20&offset=0` | Page of listings (limit 1–100). |
| GET | `/cars/{id}` | One listing, or `404`. |
| POST | `/cars` 🔒 | `201` with a `Location` header. |
| PUT | `/cars/{id}` 🔒 | Replace all editable fields. Seller only. |
| DELETE | `/cars/{id}` 🔒 | `204`. Seller only. |
| PUT | `/cars/{id}/photo` 🔒 | Multipart `photo` field. Upload or replace the cover. Seller only. |

Request body for `POST` and `PUT`. All fields are required, and unknown fields are rejected:

```json
{ "make": "Toyota", "model": "Camry", "year": 2020, "price": 18000, "milage": 65000 }
```

| Field | Rule |
| --- | --- |
| `make`, `model` | Trimmed, 1–80 characters |
| `year` | 1886–2100 |
| `price` | Whole US dollars, 0 to 2³¹−1 |
| `milage` | Kilometres, 0 to 2³¹−1 |

Responses also include `id`, `owner_id` and `photo_url` (a signed URL or `null`). Fetch the listing again to get a fresh URL.

**Errors:** `401` without a valid token · `403` when you're not the seller · `404` for a missing car · `422` for invalid input · `503` when the database is unavailable.

### Favorites

| Method | Path | Result |
| --- | --- | --- |
| PUT | `/favorites/{car_id}` 🔒 | `204`, even if already saved. `404` if the car doesn't exist. |
| DELETE | `/favorites/{car_id}` 🔒 | `204`, even if not saved. |
| GET | `/favorites/{car_id}` 🔒 | `{"saved": true \| false}` |
| GET | `/favorites?limit=20&offset=0` 🔒 | Your saved cars, newest first (limit 1–100). |

The user always comes from the token, never from request input. Deleting a car removes it from everyone's favorites.

---

## Engineering decisions

**Security**
- Passwords are hashed with **scrypt** and a per-user salt. Hashing runs in a thread pool so it doesn't block the event loop.
- Login compares digests in **constant time** and runs the hash even for unknown users, which makes username probing by timing harder.
- Only a **SHA-256 digest of each session token** is stored, so a database leak doesn't expose usable sessions.
- Auth validation errors are **redacted**, so credentials never come back in a `422` response.
- Metrics are protected by a bearer token, checked in constant time.

**Data integrity**
- Favorites use a **composite primary key** `(user_id, car_id)`, so duplicates are impossible at the database level.
- Foreign keys use `ON DELETE CASCADE`, so deleted cars and users don't leave orphan favorites.
- Schema changes go only through **Alembic migrations**.

**Uploads**
- Limits: **5 MiB** maximum, and the format is detected from the file content, not the extension.
- Images are capped at **25 million decoded pixels across all frames**, which blocks decompression bombs.
- The S3 bucket stays private. Clients get **signed URLs that expire after 5 minutes**.

**Resilience**
- Every database connection sets a `lock_timeout` (1 s) and a `statement_timeout` (5 s), so a stuck query can't hold a worker forever.
- When the database is unreachable, the API returns a clean `503 Database unavailable`, not a stack trace.
- `/ready` checks the database with a 2-second deadline and is used as the container health check.

---

## Configuration

Copy `.env.example` to `.env` for host-based development.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | n/a | PostgreSQL URL (`postgresql+psycopg://...`) |
| `TEST_DATABASE_URL` | n/a | Must point to a separate database named `motorlane_test` |
| `DB_LOCK_TIMEOUT_MS` | `1000` | Must be lower than the statement timeout |
| `DB_STATEMENT_TIMEOUT_MS` | `5000` | Per-query deadline |
| `WEB_ORIGIN` | `http://localhost:3000` | Allowed CORS origin |
| `METRICS_TOKEN` | empty | Enables `/metrics` when set |
| `S3_PHOTO_BUCKET` | n/a (`motorlane-photos` in Compose) | Bucket name |
| `S3_ENDPOINT_URL` | n/a | Endpoint the API uses for S3 |
| `S3_PUBLIC_ENDPOINT_URL` | n/a | Endpoint the browser can reach. Used for signing. |
| `S3_DOCKER_ENDPOINT_URL` | `http://moto:5000` | Overrides the internal endpoint in Compose |

<details>
<summary><b>Storage notes (Moto and AWS)</b></summary>

**Local.** Compose uses dummy AWS credentials and Moto, and signs URLs for `http://127.0.0.1:5000`. When Python runs on the host, both endpoints can use that address. The API signs the public URL directly, so don't rewrite its hostname.

Moto keeps photos **in memory**. `docker compose restart api` keeps them. Stopping or recreating Moto loses them.

**AWS.** Create a private bucket, set `S3_PHOTO_BUCKET` and the region, and leave both endpoint overrides unset. Give the app a role with `s3:PutObject`, `s3:GetObject` and `s3:DeleteObject` on the cover prefix. Boto3 uses its default credential chain. The local bucket initializer is for Moto only, so don't use it to manage AWS buckets.

</details>

---

## Observability

| Signal | Details |
| --- | --- |
| `GET /health` | Liveness: the process responds. |
| `GET /ready` | Readiness: `SELECT 1` with a 2-second timeout. `503` on failure. |
| Logs | One JSON line per request (`app.requests`) and application error (`app.*`) on stdout, correlated by `request_id`. |
| Request ID | Returned in `X-Request-ID` (including unhandled `500` responses) for correlation. |
| `GET /metrics` | Prometheus format. Requires `METRICS_TOKEN` as a bearer token. |

- Logs never include raw paths, query strings, headers, bodies, or tracebacks. Successful probes and scrapes are skipped to reduce noise.
- Prometheus exports `motorlane_http_requests_total`, `motorlane_http_errors_total`, and `motorlane_http_request_duration_seconds` by `method`, `route`, and `status`.
- Scrape each replica separately over HTTPS or a trusted network, and run one Uvicorn worker per scrape target. Alert on scrape failures and on `/ready`, so database outages get noticed.
- Use `--no-access-log` with custom Uvicorn launches to avoid duplicate raw logs.

---

## Testing

```bash
uv sync --locked
docker compose --profile test up -d --wait db-test moto-test
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
docker compose --profile test stop db-test moto-test
```

- Tests run against **real PostgreSQL** (`localhost:5434`) and Moto (`localhost:5001`). Nothing is mocked at the database layer.
- Migrations run before the suite. Each test is wrapped in an outer transaction that is rolled back, including commits made by routes.
- The test database lives on `tmpfs`, fully separate from development data. Each cover-photo test gets a fresh bucket.
- The suite covers auth, listings, ownership, photo validation, favorites, observability, and behavior when the database is down.

**Browser tests** (from the `web/` app):

```bash
npx playwright install chromium   # once
npm run test:e2e
```

This starts the test containers and creates the test bucket. Don't run pytest and Playwright at the same time, because they share the test database.

---

## Project structure

```text
app/
├── main.py              # App setup, CORS, routers, /health, /ready, /metrics
├── database.py          # Async engine, session dependency, DB timeouts
├── observability.py     # Request logging, request IDs, Prometheus histogram
├── auth/                # Accounts, login sessions, current-user dependency
├── listings/            # Car CRUD, ownership rules, photo validation, S3 storage
└── favorites/           # Save / remove / list favorites
migrations/versions/     # Alembic migrations (cars → auth → favorites → photos)
tests/                   # pytest suites against real PostgreSQL and Moto
compose.yaml             # db, moto, api + test profile (db-test, moto-test)
Dockerfile               # python:3.12-slim + uv, locked dependencies
```

---

## Known limitations

- **No refresh tokens.** Sessions last 24 hours, after which the user logs in again.
- **Offset pagination.** Simple and fine at this scale. Keyset pagination would be the next step for large tables.
- **Migrations run at container start.** That's fine for a single instance. With multiple replicas, they should move to a separate release step.
- **Moto is in-memory.** Local photos disappear when the Moto container stops.

---

## Cleanup

```bash
docker compose --profile test down      # stop everything, keep the dev database
docker compose --profile test down -v   # ⚠️ also deletes the dev database volume
```
