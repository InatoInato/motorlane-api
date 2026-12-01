import json
import logging
from uuid import UUID

from httpx import ASGITransport, AsyncClient
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import get_session
from app.main import app


async def test_ready_queries_postgres(client):
    response = await client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_database_failure_only_marks_readiness_unavailable(tmp_path):
    engine = create_async_engine(
        "postgresql+psycopg://unused@/unused",
        connect_args={"host": str(tmp_path)},
    )
    sessions = async_sessionmaker(engine)

    async def unreachable_session():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_session] = unreachable_session
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/ready")
            assert response.status_code == 503
            assert response.json() == {"status": "unavailable"}
            assert (await client.get("/health")).status_code == 200
    finally:
        del app.dependency_overrides[get_session]
        await engine.dispose()


async def test_request_log_and_metrics_use_route_templates(client, caplog, monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", "test-scraper-token")
    headers = {"Authorization": "Bearer test-scraper-token"}
    labels = {"method": "GET", "route": "/cars/{car_id}", "status": "404"}

    def request_count(scrape: str) -> float:
        return next(
            (
                sample.value
                for family in text_string_to_metric_families(scrape)
                for sample in family.samples
                if sample.name == "motorlane_http_request_duration_seconds_count"
                and sample.labels == labels
            ),
            0,
        )

    before = request_count((await client.get("/metrics", headers=headers)).text)
    with caplog.at_level(logging.INFO, logger="app.requests"):
        response = await client.get("/cars/2147483647?private=query-marker")
        await client.get("/unknown-path-marker")
    assert response.status_code == 404
    UUID(response.headers["x-request-id"])
    events = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "app.requests"
    ]
    assert len(events) == 2
    assert events[0]["route"] == "/cars/{car_id}"
    assert events[0]["request_id"] == response.headers["x-request-id"]
    assert events[0]["status"] == 404
    assert events[0]["duration_ms"] >= 0
    assert events[1]["route"] == "unmatched"
    assert "query-marker" not in caplog.text
    assert "unknown-path-marker" not in caplog.text
    assert "2147483647" not in caplog.text

    scrape = await client.get("/metrics", headers=headers)
    assert scrape.status_code == 200
    assert scrape.headers["content-type"].startswith("text/plain")
    assert request_count(scrape.text) == before + 1


async def test_metrics_require_dedicated_credentials(client, monkeypatch):
    monkeypatch.delenv("METRICS_TOKEN", raising=False)
    assert (await client.get("/metrics")).status_code == 404

    monkeypatch.setenv("METRICS_TOKEN", "test-scraper-token")
    response = await client.get("/metrics")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert "motorlane_http_request_duration_seconds" not in response.text
