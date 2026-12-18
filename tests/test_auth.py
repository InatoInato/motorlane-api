import asyncio
import hashlib
import time
from uuid import uuid4

import pytest
from conftest import TEST_DATABASE_URL
from httpx import AsyncClient
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth.models import LoginSession, User
from app.auth.service import revoke_session


async def test_session_lifecycle(client):
    assert (await client.get("/auth/me")).status_code == 200
    assert (await client.post("/auth/logout")).status_code == 204
    assert (await client.get("/auth/me")).status_code == 401
    assert (await client.post("/cars", json={})).status_code == 401


async def test_expired_session_rejected(client, session):
    await session.execute(update(LoginSession).values(expires=int(time.time()) - 1))
    await session.commit()

    response = await client.get("/auth/me")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


async def test_username_case_insensitive(client):
    await client.post(
        "/auth/register",
        json={"username": "MixedUser", "password": "test-password-123"},
    )
    login = await client.post(
        "/auth/login",
        json={"username": "mixeduser", "password": "test-password-123"},
    )
    assert login.status_code == 200
    duplicate = await client.post(
        "/auth/register",
        json={"username": "MIXEDUSER", "password": "test-password-123"},
    )
    assert duplicate.status_code == 409


async def test_concurrent_logout_is_idempotent():
    engine = create_async_engine(TEST_DATABASE_URL)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    token = f"concurrent-{uuid4().hex}"
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    username = f"logout_{uuid4().hex}"

    async with factory() as setup:
        user = User(username=username, password_hash="unused")
        setup.add(user)
        await setup.flush()
        setup.add(
            LoginSession(
                token_hash=token_hash,
                user_id=user.id,
                expires=int(time.time()) + 3600,
            )
        )
        await setup.commit()

    try:

        async def logout_once() -> None:
            async with factory() as tx:
                await revoke_session(tx, token)

        await asyncio.gather(logout_once(), logout_once())

        async with factory() as check:
            assert (
                await check.scalar(
                    select(LoginSession).where(LoginSession.token_hash == token_hash)
                )
                is None
            )
    finally:
        async with factory() as cleanup:
            await cleanup.execute(
                delete(LoginSession).where(LoginSession.token_hash == token_hash)
            )
            await cleanup.execute(delete(User).where(User.id == user.id))
            await cleanup.commit()
        await engine.dispose()


async def test_credentials(client):
    data = {"username": "testseller", "password": "test-password-123"}
    assert (await client.post("/auth/register", json=data)).status_code == 409
    data["password"] = "incorrect-password"
    assert (await client.post("/auth/login", json=data)).status_code == 401


async def test_ownership(client):
    data = {"make": "BMW", "model": "X5", "year": 2020, "price": 20000, "milage": 100}
    car = (await client.post("/cars", json=data)).json()
    other = {"username": "other", "password": "other-password-123"}
    await client.post("/auth/register", json=other)
    login = (await client.post("/auth/login", json=other)).json()
    client.headers["Authorization"] = "Bearer " + login["token"]
    assert (await client.put(f"/cars/{car['id']}", json=data)).status_code == 403
    assert (await client.delete(f"/cars/{car['id']}")).status_code == 403
    client.headers.clear()
    assert (await client.get(f"/cars/{car['id']}")).status_code == 200


async def test_password_minimum_length(client):
    credentials = {"username": "eightchars", "password": "1234567"}
    assert (await client.post("/auth/register", json=credentials)).status_code == 422
    credentials["password"] = "12345678"
    assert (await client.post("/auth/register", json=credentials)).status_code == 201
    assert (await client.post("/auth/login", json=credentials)).status_code == 200


@pytest.mark.parametrize("endpoint", ["login", "register"])
@pytest.mark.parametrize(
    ("username", "password", "location"),
    [
        ("valid_user", "fake123", ["body", "password"]),
        ("invalid username", "synthetic-password-123", ["body", "username"]),
        (None, "synthetic-password-123", ["body"]),
    ],
    ids=["short-password", "invalid-username", "invalid-body-shape"],
)
async def test_auth_validation_does_not_echo_password(
    client: AsyncClient,
    endpoint: str,
    username: str | None,
    password: str,
    location: list[str],
) -> None:
    credentials = {"username": username, "password": password}
    body = [credentials] if username is None else credentials
    response = await client.post(f"/auth/{endpoint}", json=body)

    assert response.status_code == 422
    if password in response.text:
        pytest.fail(
            "Auth validation response echoed the submitted password", pytrace=False
        )
    detail = response.json()["detail"]
    assert any(error["loc"] == location and error["msg"] for error in detail)
