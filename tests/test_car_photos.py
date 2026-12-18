from io import BytesIO
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from conftest import TEST_DATABASE_URL
from PIL import Image
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_cars import CAR

from app.database import get_session
from app.listings import storage as photo_storage
from app.main import app

MOTO_ENDPOINT = "http://localhost:5001"


@pytest.fixture
def photo_bucket(monkeypatch):
    name = f"motorlane-test-{uuid4().hex}"
    for key, value in {
        "AWS_ACCESS_KEY_ID": "motorlane-test",
        "AWS_SECRET_ACCESS_KEY": "motorlane-test",
        "AWS_DEFAULT_REGION": "us-east-1",
        "S3_ENDPOINT_URL": MOTO_ENDPOINT,
        "S3_PUBLIC_ENDPOINT_URL": MOTO_ENDPOINT,
        "S3_PHOTO_BUCKET": name,
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("AWS_SECURITY_TOKEN", raising=False)
    photo_storage.s3_client.cache_clear()
    photo_storage.ensure_local_bucket()
    photo_storage.ensure_local_bucket()
    storage = photo_storage.s3_client(MOTO_ENDPOINT)
    try:
        yield storage, name
    finally:
        for key in keys(storage, name):
            storage.delete_object(Bucket=name, Key=key)
        storage.delete_bucket(Bucket=name)
        photo_storage.s3_client.cache_clear()


def keys(storage, name):
    return {
        obj["Key"] for obj in storage.list_objects_v2(Bucket=name).get("Contents", [])
    }


def image_bytes(format="PNG", color="blue"):
    out = BytesIO()
    Image.new("RGB", (16, 16), color).save(out, format=format)
    return out.getvalue()


async def upload(client, path, data):
    return await client.put(
        f"{path}/photo", files={"photo": ("cover.png", data, "image/png")}
    )


@pytest.mark.parametrize(("format", "mime"), photo_storage.FORMATS.items())
async def test_cover_upload_and_signed_download(client, photo_bucket, format, mime):
    storage, name = photo_bucket
    created = await client.post("/cars", json=CAR)
    path = created.headers["location"]
    assert created.json()["photo_url"] is None

    data = image_bytes(format)
    response = await upload(client, path, data)
    assert response.status_code == 200
    assert "photo_key" not in response.json()
    url = response.json()["photo_url"]
    signed = urlsplit(url)
    assert signed.netloc == "localhost:5001"
    assert parse_qs(signed.query)["X-Amz-Expires"] == ["300"]

    await client.put(f"/favorites/{created.json()['id']}")
    async with httpx.AsyncClient() as host:
        for download_url in (
            url,
            (await client.get(path)).json()["photo_url"],
            (await client.get("/cars")).json()[0]["photo_url"],
            (await client.get("/favorites")).json()[0]["photo_url"],
        ):
            downloaded = await host.get(download_url)
            assert downloaded.status_code == 200
            assert downloaded.headers["content-type"] == mime
            assert downloaded.content == data

    assert (await client.delete(path)).status_code == 204
    assert keys(storage, name) == set()


async def test_cover_validation_and_ownership(client, photo_bucket):
    storage, name = photo_bucket
    path = (await client.post("/cars", json=CAR)).headers["location"]
    assert (await upload(client, path, b"not an image")).status_code == 415
    assert (await upload(client, path, image_bytes("JPEG")[:-10])).status_code == 415
    assert (
        await upload(client, path, b"x" * (photo_storage.MAX_PHOTO_BYTES + 1))
    ).status_code == 413
    client.headers.pop("Authorization")
    assert (await upload(client, path, image_bytes())).status_code == 401

    account = {"username": "another", "password": "another-password"}
    await client.post("/auth/register", json=account)
    token = (await client.post("/auth/login", json=account)).json()["token"]
    client.headers["Authorization"] = f"Bearer {token}"
    assert (await upload(client, path, image_bytes())).status_code == 403
    assert keys(storage, name) == set()


async def test_cover_replacement_keeps_old_cover_on_failure(
    client, session, photo_bucket, monkeypatch
):
    storage, name = photo_bucket
    path = (await client.post("/cars", json=CAR)).headers["location"]
    original = image_bytes()
    assert (await upload(client, path, original)).status_code == 200
    original_keys = keys(storage, name)
    assert len(original_keys) == 1

    # Moto rejects the write to a bucket that doesn't exist.
    replacement = image_bytes(color="red")
    with monkeypatch.context() as env:
        env.setenv("S3_PHOTO_BUCKET", name + "-missing")
        assert (await upload(client, path, replacement)).status_code == 503

    # A real PostgreSQL write failure rolls back the swap, even after S3 accepted it.
    await session.execute(
        text("""
        CREATE FUNCTION pg_temp.reject_cover_update() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'test cover write failed'; END
        $$
    """)
    )
    await session.execute(
        text("""
        CREATE TRIGGER reject_cover_update BEFORE UPDATE OF photo_key ON cars
        FOR EACH ROW EXECUTE FUNCTION pg_temp.reject_cover_update()
    """)
    )
    await session.commit()
    assert (await upload(client, path, replacement)).status_code == 500
    assert keys(storage, name) == original_keys

    async with httpx.AsyncClient() as host:
        url = (await client.get(path)).json()["photo_url"]
        assert (await host.get(url)).content == original

        await session.execute(text("DROP TRIGGER reject_cover_update ON cars"))
        await session.commit()
        replaced = await upload(client, path, replacement)
        assert replaced.status_code == 200
        current_keys = keys(storage, name)
        assert len(current_keys) == 1 and current_keys.isdisjoint(original_keys)
        assert (await host.get(url)).status_code == 404
        assert (await host.get(replaced.json()["photo_url"])).content == replacement


async def test_cover_lock_denial_cleans_upload_and_keeps_original(
    client, session, photo_bucket
):
    storage, name = photo_bucket
    created = await client.post("/cars", json=CAR)
    path, car_id = created.headers["Location"], created.json()["id"]
    original = image_bytes()
    uploaded = await upload(client, path, original)
    assert uploaded.status_code == 200
    photo_key = text("SELECT photo_key FROM cars WHERE id = :car_id")
    original_key = await session.scalar(photo_key, {"car_id": car_id})
    assert original_key
    assert keys(storage, name) == {original_key}

    # Reject the swap after the upload with PostgreSQL's lock-not-available SQLSTATE.
    await session.execute(
        text("""
        CREATE FUNCTION pg_temp.reject_cover_lock() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'synthetic cover lock denial' USING ERRCODE = '55P03'; END
        $$
    """)
    )
    await session.execute(
        text("""
        CREATE TRIGGER reject_cover_lock BEFORE UPDATE OF photo_key ON cars
        FOR EACH ROW EXECUTE FUNCTION pg_temp.reject_cover_lock()
    """)
    )
    await session.commit()

    failed = await upload(client, path, image_bytes(color="red"))
    assert failed.status_code == 503
    assert failed.json() == {"detail": "Database unavailable"}
    assert await session.scalar(photo_key, {"car_id": car_id}) == original_key
    assert keys(storage, name) == {original_key}
    async with httpx.AsyncClient() as host:
        original_download = await host.get(uploaded.json()["photo_url"])
    assert original_download.status_code == 200
    assert original_download.content == original


async def test_cover_unknown_commit_retains_possibly_referenced_upload(photo_bucket):
    storage, name = photo_bucket
    engine = create_async_engine(TEST_DATABASE_URL)
    try:
        async with engine.connect() as connection:
            # Keep real top-level commits isolated without leaving persistent test rows.
            for table in ("users", "login_sessions", "cars"):
                await connection.execute(
                    text(
                        f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)"
                    )
                )
            await connection.commit()
            sessions = async_sessionmaker(bind=connection, expire_on_commit=False)

            async def committing_session():
                async with sessions() as session:
                    yield session

            app.dependency_overrides[get_session] = committing_session
            try:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client:
                    credentials = {
                        "username": "coverseller",
                        "password": "photo-test-password",
                    }
                    assert (
                        await client.post("/auth/register", json=credentials)
                    ).status_code == 201
                    login = await client.post("/auth/login", json=credentials)
                    assert login.status_code == 200
                    client.headers["Authorization"] = f"Bearer {login.json()['token']}"
                    created = await client.post("/cars", json=CAR)
                    assert created.status_code == 201
                    path, car_id = created.headers["Location"], created.json()["id"]
                    assert (
                        await upload(client, path, image_bytes())
                    ).status_code == 200
                    photo_key = text("SELECT photo_key FROM cars WHERE id = :car_id")
                    original_key = await connection.scalar(
                        photo_key, {"car_id": car_id}
                    )
                    assert original_key

                    await connection.execute(
                        text("""
                        CREATE FUNCTION pg_temp.report_unknown_cover_commit() RETURNS trigger
                        LANGUAGE plpgsql AS $$
                        BEGIN RAISE EXCEPTION 'synthetic unknown outcome' USING ERRCODE = '40003'; END
                        $$
                        """)
                    )
                    await connection.execute(
                        text("""
                        CREATE CONSTRAINT TRIGGER report_unknown_cover_commit
                        AFTER UPDATE OF photo_key ON cars DEFERRABLE INITIALLY DEFERRED
                        FOR EACH ROW EXECUTE FUNCTION pg_temp.report_unknown_cover_commit()
                        """)
                    )
                    await connection.commit()

                    replacement = image_bytes(color="red")
                    failed = await upload(client, path, replacement)
                    assert failed.is_server_error
                    assert "synthetic unknown outcome" not in failed.text
                    assert (
                        await connection.scalar(photo_key, {"car_id": car_id})
                        == original_key
                    )
                    assert original_key in keys(storage, name)
                    candidates = keys(storage, name) - {original_key}
                    assert len(candidates) == 1
                    object_data = storage.get_object(Bucket=name, Key=candidates.pop())
                    assert object_data["Body"].read() == replacement
            finally:
                del app.dependency_overrides[get_session]
    finally:
        await engine.dispose()


async def test_cover_rejects_excessive_decoded_pixels(client, photo_bucket):
    storage, name = photo_bucket
    path = (await client.post("/cars", json=CAR)).headers["location"]
    out = BytesIO()
    Image.new("1", (5001, 5001)).save(out, format="PNG")
    assert len(out.getvalue()) < photo_storage.MAX_PHOTO_BYTES

    response = await upload(client, path, out.getvalue())
    assert response.status_code == 415
    assert keys(storage, name) == set()


def test_empty_s3_endpoint_env_normalizes_to_none(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("S3_PHOTO_BUCKET", "test-bucket")
    monkeypatch.setenv("S3_ENDPOINT_URL", "")
    monkeypatch.setenv("S3_PUBLIC_ENDPOINT_URL", "")
    photo_storage.s3_client.cache_clear()
    try:
        url = photo_storage.photo_url("covers/1/test")
        assert url.startswith("https://")
    finally:
        photo_storage.s3_client.cache_clear()
