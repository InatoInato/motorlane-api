# Work Log

## 2026-12-18 — Pre-Commit QA Gate Hardening & Observability Completion

### Summary
Resolved all 7 confirmed blockers from the initial QA Gate (`FAIL`), added structured application logging (`request_id` correlation) and Prometheus request/error counters, closed 5 test mutation gaps, and synchronized project documentation.

### Changed Files
- `app/listings/routes.py`, `app/favorites/routes.py` — Bounded `offset` query parameter (`0 <= offset <= 2_147_483_647`) to prevent PostgreSQL `BIGINT` overflow 500s.
- `app/auth/service.py` — Replaced `session.get` + `session.delete` in `revoke_session` with an atomic idempotent SQL `DELETE`.
- `app/auth/dependencies.py` — Added `WWW-Authenticate: Bearer` header on orphaned-session `401`.
- `app/listings/schemas.py` — Added `_reject_nul` validator on `CarName` to return `422` instead of PostgreSQL `DataError` 500.
- `app/listings/storage.py` — Normalized empty `S3_ENDPOINT_URL` / `S3_PUBLIC_ENDPOINT_URL` values to `None`.
- `app/observability.py`, `app/main.py` — Added `current_request_id` `ContextVar`, `JsonLogFormatter` on `app` logger hierarchy, `UnhandledErrorMiddleware` inside CORS/`RequestMonitoring` so `500` responses retain `X-Request-ID` and CORS, `motorlane_http_requests_total` and `motorlane_http_errors_total` counters, sanitized DB failure/readiness logs, and fail-closed whitespace check on `METRICS_TOKEN`.
- `tests/test_auth.py`, `tests/test_cars.py`, `tests/test_car_photos.py`, `tests/test_favorites.py`, `tests/test_observability.py` — Moved mid-file imports, rewrote favorites concurrency test to call `save_favorite`, asserted full descending order, and added regression tests for `offset` bounds, NUL bytes, concurrent logout, expired sessions, case-insensitive usernames, pixel-limit rejection, empty S3 endpoint env, `/metrics` auth & counters, unhandled `500` correlation/CORS, and `JsonLogFormatter`.
- `.gitignore`, `README.md`, `docs/STATUS.md`, `docs/WORK_LOG.md` — Deduplicated `.gitignore`, aligned `S3_PHOTO_BUCKET` default & observability docs, and created status/work logs.

### Key Decisions
1. Placed `UnhandledErrorMiddleware` inside `CORSMiddleware` and `RequestMonitoring` (rather than `@app.exception_handler(Exception)`) so unhandled `500` responses preserve `X-Request-ID`, CORS headers, and error metrics.
2. Configured structured JSON formatting on the `"app"` parent logger while letting `app.requests` pass through pre-serialized JSON, keeping `caplog` compatible when lifespan is skipped in tests.
3. Kept `favorites(car_id)` index and EXIF stripping out of scope as documented non-blocking follow-ups to avoid unrequested schema/behavior changes right before commit.

### Verification & QA Gate
- **Static checks:** `uv run ruff check .`, `uv run ruff check --select E402 .`, and `uv run ruff format --check .` — **PASS** (`38 files already formatted`).
- **Test suite:** `uv run pytest -v` against `db-test` (PostgreSQL 17) and `moto-test` (Moto 5.1.22) — **94 passed in 19.41s** (0 skipped, 0 failed).
- **Live runtime check:** Temporary `uvicorn app.main:app --port 8001 --no-access-log` verified `GET /health` (`200`), `GET /ready` (`200`), `GET /cars?offset=99999999999999999999` (`422`), `GET /metrics` unauthenticated (`401` + `WWW-Authenticate: Bearer`), `GET /metrics` with Bearer token (`200`, `cache-control: no-store`, `motorlane_http_requests_total`, `motorlane_http_errors_total`, `motorlane_http_request_duration_seconds`), and correlated JSON request logs on stdout.
- **QA Gate:** Independent read-only QA re-review verdict — **PASS** (0 blockers).
