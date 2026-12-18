# Project Status

## Architecture
- **Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0 (async), PostgreSQL 17, Alembic, S3 (`boto3` / Moto locally), Pillow, Prometheus client, pytest, Ruff, uv, Docker Compose.
- **Modules:**
  - `app/main.py` — FastAPI app, `UnhandledErrorMiddleware`, `CORSMiddleware`, `RequestMonitoring`, router registration, `/health`, `/ready`, `/metrics`.
  - `app/database.py` — Async engine with PostgreSQL `lock_timeout` (1 s) and `statement_timeout` (5 s), session dependency, transient/unknown-commit error classifiers.
  - `app/observability.py` — Request ID `ContextVar`, `JsonLogFormatter` for `app.*` stdout logs, `UnhandledErrorMiddleware`, `RequestMonitoring` middleware, Prometheus metrics (`motorlane_http_requests_total`, `motorlane_http_errors_total`, `motorlane_http_request_duration_seconds`), Bearer-protected `/metrics`.
  - `app/auth/` — Account registration/login (scrypt in threadpool, constant-time compare, case-insensitive usernames), SHA-256 opaque 24h sessions, idempotent logout.
  - `app/listings/` — Paginated car CRUD, bounded `offset`/`limit`, NUL-byte rejection, ownership enforcement, cover photo upload validation (5 MiB, 25M decoded pixels, JPEG/PNG/WebP), S3 storage with empty-endpoint normalization and DB/S3 failure rollback (`40003` unknown-commit safety).
  - `app/favorites/` — Idempotent save/remove (`ON CONFLICT DO NOTHING`, `FOR KEY SHARE` car lock), descending newest-first pagination, `ON DELETE CASCADE` cleanup.
  - `migrations/versions/` — Alembic migrations `0001` through `0004`.

## Completed Work
- Core Auth, Listings, Cover Photos, Favorites, and PostgreSQL Resilience features implemented and covered by real PostgreSQL 17 + Moto integration tests.
- Observability hardened: structured JSON application logs (`app.*`) correlated via `request_id` `ContextVar`, explicit request and error counters (`motorlane_http_requests_total`, `motorlane_http_errors_total`), sanitized `500` JSON responses preserving `X-Request-ID` and CORS, and fail-closed whitespace handling on `METRICS_TOKEN`.
- Pre-commit QA blockers resolved: bounded `offset` (`<= 2_147_483_647`) on `/cars` and `/favorites`, rejected `\x00` NUL bytes in `CarName`, made `revoke_session` atomic/idempotent under concurrent logout, added `WWW-Authenticate: Bearer` on orphaned-session `401`, normalized empty `S3_ENDPOINT_URL`/`S3_PUBLIC_ENDPOINT_URL` env vars to `None`, deduplicated `.gitignore`, and expanded tests to close mutation gaps.

## Known Non-Blocking Risks
- **Multipart upload before auth:** FastAPI parses `UploadFile` before resolving `CurrentUser` on `PUT /cars/{car_id}/photo`; enforce body size limits (e.g., `6m`) at the reverse proxy.
- **EXIF metadata:** Validated cover images are stored as original bytes without stripping EXIF metadata.
- **Database indexes & pruning:** `favorites(car_id)` has no standalone index for `ON DELETE CASCADE` car deletes; expired `login_sessions` are not pruned automatically and use 32-bit `Integer` `expires`.
- **Auth rate limiting & CORS headers:** No built-in rate limiting on `/auth/register` or `/auth/login` (scrypt memory pressure); `CORSMiddleware` does not explicitly set `expose_headers` for `X-Request-ID` / `Location`.
- **Container privileges:** `Dockerfile` runs as `root` (no unprivileged `USER`).

## Next Steps
- Run the final verification suite and independent QA Gate re-review, then commit and push on a release branch.
- Address non-blocking production hardening items (`favorites(car_id)` index migration, EXIF stripping, non-root `Dockerfile` user, edge rate limiting) in a follow-up ticket.
