Motorlane API

A car listings backend built with FastAPI and PostgreSQL. Sellers publish cars and upload cover photos, and signed-in users save the ones they like.

It's a small app on purpose, built with care for the parts that matter once something is actually running: ownership checks, migrations, health probes, logs, metrics and tests against a real database.

Highlights
Ownership rules. Listing writes need a bearer token, and only the seller can edit, delete or upload a cover.
Safe photo uploads. JPEG, PNG and WebP with size and pixel limits, stored in S3 and served through signed URLs that expire after five minutes.
Predictable favorites. Saving and removing are idempotent, and a composite primary key prevents duplicates.
Built to be observed. Separate liveness and readiness checks, JSON request logs with request IDs, and token-protected Prometheus metrics.
Tests on real PostgreSQL. Migrations run first, and every test is rolled back. Browser tests use Playwright.
One command to start. Docker Compose brings up the database, local S3 (Moto), migrations and the API.

Stack: Python, FastAPI, PostgreSQL, Alembic, S3, Docker Compose, pytest, Playwright, Ruff, uv.

Quick start

From api/:

bash
docker compose up --build -d --wait api
curl http://localhost:8000/health

Then open http://localhost:8000/docs to explore the API.

PostgreSQL is available on localhost:5433. The credentials in Compose are for local development only.

Run Python on your machine

PostgreSQL and Moto stay in Docker:

bash
docker compose up -d --wait db moto
uv sync --locked
# First setup: copies the example. If you already have .env, add the AWS_* and S3_* values to it.
cp -n .env.example .env
uv run --env-file .env python -m app.listings.storage   # create the bucket, safe to repeat
uv run --env-file .env alembic upgrade head
uv run --env-file .env uvicorn app.main:app --reload --port 8000 --no-access-log

If port 8000 is busy, stop the Compose API with docker compose stop api.

API
Method	Path	What it does
POST	/cars	Create a listing (201 with a Location header)
GET	/cars?limit=20&offset=0	List cars by ID, up to 100 per page
GET	/cars/{id}	Get one car
PUT	/cars/{id}	Replace all editable fields
DELETE	/cars/{id}	Delete permanently (204)
PUT	/cars/{id}/photo	Upload or replace the cover
PUT	/favorites/{car_id}	Save a car
DELETE	/favorites/{car_id}	Remove a saved car
GET	/favorites?limit=20&offset=0	Your saved cars, newest first
GET	/favorites/{car_id}	Check whether a car is saved
Listings

POST and PUT /cars/{id} take the same fields, all required:

json
{"make":"Toyota","model":"Camry","year":2020,"price":18000,"milage":65000}
Responses add an integer id and photo_url (a signed URL or null). Fetch the listing again for a fresh URL.
price is in whole US dollars and milage is in kilometres. Both are non-negative 32-bit integers.
make and model are trimmed and limited to 80 characters. year must be 1886–2100.
Unknown fields are rejected. Invalid input returns 422, and a missing car returns 404 with {"detail":"Car not found"}.
bash
# TOKEN is a seller's bearer token
curl -i http://localhost:8000/cars \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"make":"Toyota","model":"Camry","year":2020,"price":18000,"milage":65000}'

curl 'http://localhost:8000/cars?limit=10&offset=0'
Favorites

Run uv run alembic upgrade head if your database predates this feature.

The user always comes from the bearer session, never from request input.
PUT and DELETE return 204, even when repeated.
Saving a missing car returns 404. Removing a missing or deleted favorite returns 204.
GET /favorites/{car_id} returns {"saved": true|false}.
Page size is 1–100, with car ID as a stable tie breaker.
Deleting a car also removes it from everyone's favorites.
Cover photos

In the web app, open a listing you own, pick a file under Cover photo, then select Upload cover or Replace cover.

The API takes multipart PUT /cars/{id}/photo with a photo field and the seller's token. Limits: JPEG, PNG or WebP, up to 5 MiB and 25 million decoded pixels across frames.

Storage setup

Local. Compose uses dummy AWS credentials and Moto.

Variable	Purpose
S3_PHOTO_BUCKET	Bucket name
S3_ENDPOINT_URL	Storage endpoint used by the API
S3_PUBLIC_ENDPOINT_URL	Endpoint the browser can reach
S3_DOCKER_ENDPOINT_URL	Overrides the internal Compose endpoint (http://moto:5000)

Compose signs URLs for http://127.0.0.1:5000. When Python runs on the host, both endpoints can use that address. The API signs the public URL directly, so don't rewrite its hostname.

Moto keeps photos in memory. docker compose restart api keeps them, while stopping or recreating Moto loses them.

AWS. Create a private bucket, set S3_PHOTO_BUCKET and the region, leave both endpoint overrides unset, and give the app a role with s3:PutObject, s3:GetObject and s3:DeleteObject on the cover prefix. Boto3 uses its default credential chain. The local bucket initializer is for Moto only, so don't use it to manage AWS buckets.

Monitoring and logs
GET /health checks that the API process responds.
GET /ready runs a PostgreSQL query with a two-second timeout and returns 503 if it fails. Compose uses it as the API health check.
Each request logs one JSON line to stdout with the route template, status, duration and request ID. Normal responses return the ID in X-Request-ID.
Logs leave out raw paths, queries, headers and bodies, and skip successful probes and scrapes. Use --no-access-log with custom Uvicorn launches to avoid duplicate raw logs.

To enable GET /metrics, set METRICS_TOKEN and have a Prometheus-compatible collector send it as a bearer token over HTTPS or a trusted private network. The motorlane_http_request_duration_seconds histogram gives request counts, status codes and latency by route. Run one Uvicorn worker per scrape target and scrape each replica separately. Watch scrape availability and probe /ready too, so you catch database outages.

Tests and checks
bash
uv sync --locked
docker compose --profile test up -d --wait db-test moto-test
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
docker compose --profile test stop db-test moto-test
Tests use PostgreSQL on localhost:5434 and Moto on localhost:5001.
Each test rolls back an outer transaction, including commits made by routes. Cover tests get a fresh bucket each time.
Test storage is disposable and separate from development data. An optional TEST_DATABASE_URL must point to a separate database named motorlane_test.

For browser tests, run these from web/:

bash
npx playwright install chromium   # once
npm run test:e2e

This starts the test containers and creates the browser test bucket. Don't run pytest and Playwright at the same time, since they share a database.

Project layout
File	Contents
app/main.py	Routes
app/schemas.py	Request and response schemas
app/database.py	Models and session setup

Alembic owns all schema changes. There are no repository or service layers: at this size, they'd add indirection without much benefit.

Cleanup
bash
docker compose --profile test down      # keeps the development database
docker compose --profile test down -v   # also deletes it, for a fresh start
