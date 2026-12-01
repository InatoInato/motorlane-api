import asyncio
import os
import subprocess
import sys
from pathlib import Path
from time import perf_counter
from uuid import UUID, uuid4

import psycopg
import pytest
from conftest import TEST_DATABASE_URL
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

ORIGIN = "http://motorlane-qa.local"
LIMITS = {"DB_LOCK_TIMEOUT_MS": "250", "DB_STATEMENT_TIMEOUT_MS": "1500"}
CAR = {"make": "QA", "model": "Resilience", "year": 2020, "price": 20000, "milage": 100}


def run_probe(
    name: str,
    database_url: str = TEST_DATABASE_URL,
    **settings: str,
) -> subprocess.CompletedProcess[str]:
    # Import the application in a fresh process so its engine uses these settings.
    env = {**os.environ, "DATABASE_URL": database_url, "WEB_ORIGIN": ORIGIN}
    for key in LIMITS:
        env.pop(key, None)
    env.update(settings)
    api_directory = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = str(api_directory)
    return subprocess.run(
        [sys.executable, "-B", __file__, name],
        cwd=api_directory,
        env=env,
        capture_output=True,
        check=False,
        text=True,
        timeout=15,
    )


@pytest.mark.parametrize(
    ("settings", "expected"),
    [({}, "1000,5000"), (LIMITS, "250,1500")],
    ids=["defaults", "overrides"],
)
def test_production_engine_configures_postgres_deadlines(settings, expected):
    probe = run_probe("settings", **settings)
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.strip() == expected


@pytest.mark.parametrize(
    ("settings", "key"),
    [
        ({"DB_LOCK_TIMEOUT_MS": "0"}, "DB_LOCK_TIMEOUT_MS"),
        ({"DB_LOCK_TIMEOUT_MS": "no"}, "DB_LOCK_TIMEOUT_MS"),
        ({"DB_STATEMENT_TIMEOUT_MS": "-1"}, "DB_STATEMENT_TIMEOUT_MS"),
        ({"DB_STATEMENT_TIMEOUT_MS": "2147483648"}, "DB_STATEMENT_TIMEOUT_MS"),
        ({"DB_LOCK_TIMEOUT_MS": "5000"}, "DB_LOCK_TIMEOUT_MS"),
        ({"DB_LOCK_TIMEOUT_MS": "5001"}, "DB_LOCK_TIMEOUT_MS"),
    ],
)
def test_engine_rejects_invalid_deadline_config(settings, key):
    probe = run_probe("settings", **settings)
    assert probe.returncode != 0
    assert key in probe.stderr


def test_postgres_cancels_long_statement():
    probe = run_probe("statement", **LIMITS)
    assert probe.returncode == 0, probe.stdout + probe.stderr
    print(probe.stdout, end="")


def test_lock_timeout_leaves_listing_intact_and_allows_later_write():
    probe = run_probe("locked_write", **LIMITS)
    assert probe.returncode == 0, probe.stdout + probe.stderr
    print(probe.stdout, end="")


def test_outage_returns_sanitized_503_with_cors_and_request_id(tmp_path):
    unavailable_url = f"postgresql+psycopg://unused@/motorlane_test?host={tmp_path}"
    probe = run_probe("outage", unavailable_url, **LIMITS)
    assert probe.returncode == 0, probe.stdout + probe.stderr
    print(probe.stdout, end="")


def test_anonymous_auth_requires_no_postgres_connection_during_outage(tmp_path):
    unavailable_url = f"postgresql+psycopg://unused@/motorlane_test?host={tmp_path}"
    probe = run_probe("anonymous", unavailable_url, **LIMITS)
    assert probe.returncode == 0, probe.stdout + probe.stderr
    print(probe.stdout, end="")


async def probe_settings(engine):
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT setting FROM pg_settings "
                "WHERE name IN ('lock_timeout', 'statement_timeout') ORDER BY name"
            )
        )
        print(",".join(result.scalars()))


async def probe_statement(engine):
    async with engine.connect() as connection:
        started = perf_counter()
        with pytest.raises(DBAPIError) as error:
            async with asyncio.timeout(4):
                await connection.execute(text("SELECT pg_sleep(3)"))
        elapsed = perf_counter() - started
        print(
            f"Statement duration: {elapsed:.3f} s, SQLSTATE {error.value.orig.sqlstate}"
        )
        assert error.value.orig.sqlstate == "57014"
        assert 1 <= elapsed < 3


async def probe_locked_write(client, engine):
    username = f"qa_{uuid4().hex}"
    credentials = {"username": username, "password": "test-password-123"}
    path = None
    try:
        registered = await client.post("/auth/register", json=credentials)
        assert registered.status_code == 201
        login = await client.post("/auth/login", json=credentials)
        assert login.status_code == 200
        client.headers["Authorization"] = f"Bearer {login.json()['token']}"
        created = await client.post("/cars", json=CAR)
        assert created.status_code == 201
        path = created.headers["Location"]
        car = created.json()

        dsn = engine.url.set(drivername="postgresql").render_as_string(
            hide_password=False
        )
        async with await psycopg.AsyncConnection.connect(dsn) as blocker:
            locked = await blocker.execute(
                "SELECT id FROM cars WHERE id = %s FOR UPDATE", (car["id"],)
            )
            assert await locked.fetchone() == (car["id"],)
            started = perf_counter()
            try:
                async with asyncio.timeout(3):
                    response = await client.delete(path)
            except TimeoutError:
                pytest.fail(f"Blocked write exceeded {perf_counter() - started:.3f} s")
            elapsed = perf_counter() - started
            print(f"Blocked write: HTTP {response.status_code} in {elapsed:.3f} s")
            assert_unavailable(response)
            assert 0.15 <= elapsed < 2
            stored = await blocker.execute(
                "SELECT owner_id, price FROM cars WHERE id = %s", (car["id"],)
            )
            assert await stored.fetchone() == (car["owner_id"], car["price"])
            await blocker.rollback()

        updated = await client.put(path, json={**CAR, "price": 21000})
        assert updated.status_code == 200
        assert (await client.get(path)).json() == {**car, "price": 21000}
    finally:
        if path:
            await client.delete(path)
        # Only remove this probe's account and sessions from the disposable database.
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "DELETE FROM login_sessions WHERE user_id IN "
                    "(SELECT id FROM users WHERE username = :username)"
                ),
                {"username": username},
            )
            await connection.execute(
                text("DELETE FROM users WHERE username = :username"),
                {"username": username},
            )


def assert_unavailable(response):
    assert response.status_code == 503
    assert response.headers["Access-Control-Allow-Origin"] == ORIGIN
    UUID(response.headers["X-Request-ID"])
    detail = response.json()["detail"]
    assert isinstance(detail, str) and detail
    for internal in ("postgresql", "psycopg", "SELECT", "Traceback", "/tmp"):
        assert internal not in detail


async def probe_outage(client):
    started = perf_counter()
    async with asyncio.timeout(3):
        response = await client.get("/cars")
    elapsed = perf_counter() - started
    print(f"Outage: HTTP {response.status_code} in {elapsed:.3f} s")
    assert_unavailable(response)
    assert elapsed < 2
    health = await client.get("/health")
    assert health.status_code == 200
    ready = await client.get("/ready")
    assert ready.status_code == 503
    assert ready.json() == {"status": "unavailable"}


async def probe_anonymous(client, engine):
    connect_attempts = checkouts = 0

    @event.listens_for(engine.sync_engine, "do_connect")
    def record_attempt(*args):
        nonlocal connect_attempts
        connect_attempts += 1

    @event.listens_for(engine.sync_engine, "checkout")
    def record_checkout(*args):
        nonlocal checkouts
        checkouts += 1

    for headers in (
        {},
        {"Authorization": "Basic dGVzdDp0ZXN0"},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer  "},
    ):
        response = await client.get("/auth/me", headers=headers)
        print(
            f"Anonymous response: HTTP {response.status_code}, "
            f"attempts {connect_attempts}, checkouts {checkouts}"
        )
        assert response.status_code == 401
        assert response.json() == {"detail": "Please sign in"}
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert response.headers["Access-Control-Allow-Origin"] == ORIGIN
        UUID(response.headers["X-Request-ID"])
        assert (connect_attempts, checkouts) == (0, 0)

    # A credential that needs verification should hit the real, unavailable driver.
    response = await client.get(
        "/auth/me", headers={"Authorization": "Bearer qa-token"}
    )
    assert_unavailable(response)
    assert connect_attempts > 0
    assert checkouts == 0


async def main(name):
    from app.database import engine
    from app.main import app

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://qa",
            headers={"Origin": ORIGIN},
        ) as client:
            if name == "settings":
                await probe_settings(engine)
            elif name == "statement":
                await probe_statement(engine)
            elif name == "locked_write":
                await probe_locked_write(client, engine)
            elif name == "outage":
                await probe_outage(client)
            elif name == "anonymous":
                await probe_anonymous(client, engine)
            else:
                raise ValueError(f"Unknown probe {name}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
