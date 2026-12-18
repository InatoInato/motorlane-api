import json
import logging
from io import StringIO
from uuid import UUID

from httpx import ASGITransport, AsyncClient
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import get_session
from app.main import app
from app.observability import (
    JsonLogFormatter,
    configure_request_logging,
    current_request_id,
)


def metric_value(scrape: str, name: str, labels: dict[str, str]) -> float:
    return next(
        (
            sample.value
            for family in text_string_to_metric_families(scrape)
            for sample in family.samples
            if sample.name == name and sample.labels == labels
        ),
        0.0,
    )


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
    not_found_labels = {"method": "GET", "route": "/cars/{car_id}", "status": "404"}
    ok_labels = {"method": "GET", "route": "/cars", "status": "200"}
    probe_labels = {"method": "GET", "route": "/health", "status": "200"}

    before_scrape = (await client.get("/metrics", headers=headers)).text
    before_404_dur = metric_value(
        before_scrape, "motorlane_http_request_duration_seconds_count", not_found_labels
    )
    before_404_req = metric_value(
        before_scrape, "motorlane_http_requests_total", not_found_labels
    )
    before_404_err = metric_value(
        before_scrape, "motorlane_http_errors_total", not_found_labels
    )
    before_200_req = metric_value(
        before_scrape, "motorlane_http_requests_total", ok_labels
    )
    before_200_err = metric_value(
        before_scrape, "motorlane_http_errors_total", ok_labels
    )

    with caplog.at_level(logging.INFO, logger="app.requests"):
        ok_resp = await client.get("/cars")
        response = await client.get("/cars/2147483647?private=query-marker")
        await client.get("/unknown-path-marker")
        assert (await client.get("/health")).status_code == 200

    assert ok_resp.status_code == 200
    assert response.status_code == 404
    UUID(response.headers["x-request-id"])
    events = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == "app.requests"
    ]
    assert len(events) == 3
    assert events[0]["route"] == "/cars"
    assert events[0]["status"] == 200
    assert events[1]["route"] == "/cars/{car_id}"
    assert events[1]["request_id"] == response.headers["x-request-id"]
    assert events[1]["status"] == 404
    assert events[1]["duration_ms"] >= 0
    assert events[2]["route"] == "unmatched"
    assert "query-marker" not in caplog.text
    assert "unknown-path-marker" not in caplog.text
    assert "2147483647" not in caplog.text

    scrape = await client.get("/metrics", headers=headers)
    assert scrape.status_code == 200
    assert scrape.headers["content-type"].startswith("text/plain")
    assert scrape.headers["cache-control"] == "no-store"
    assert (
        metric_value(
            scrape.text,
            "motorlane_http_request_duration_seconds_count",
            not_found_labels,
        )
        == before_404_dur + 1
    )
    assert (
        metric_value(scrape.text, "motorlane_http_requests_total", not_found_labels)
        == before_404_req + 1
    )
    assert (
        metric_value(scrape.text, "motorlane_http_errors_total", not_found_labels)
        == before_404_err + 1
    )
    assert (
        metric_value(scrape.text, "motorlane_http_requests_total", ok_labels)
        == before_200_req + 1
    )
    assert (
        metric_value(scrape.text, "motorlane_http_errors_total", ok_labels)
        == before_200_err
    )
    assert (
        metric_value(scrape.text, "motorlane_http_requests_total", probe_labels) == 0.0
    )


async def test_metrics_require_dedicated_credentials(client, monkeypatch):
    monkeypatch.delenv("METRICS_TOKEN", raising=False)
    assert (await client.get("/metrics")).status_code == 404

    monkeypatch.setenv("METRICS_TOKEN", "   ")
    assert (await client.get("/metrics")).status_code == 404

    monkeypatch.setenv("METRICS_TOKEN", "test-scraper-token")
    for headers in (
        {},
        {"Authorization": "Bearer wrong-token"},
        {"Authorization": "Basic dGVzdDp0ZXN0"},
    ):
        response = await client.get("/metrics", headers=headers)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"
        assert "motorlane_http_" not in response.text


async def test_unhandled_500_preserves_request_id_cors_and_metrics(caplog, monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", "test-scraper-token")
    route_path = "/__test_unhandled_500"

    async def boom() -> None:
        raise RuntimeError("secret-boom-details")

    app.add_api_route(route_path, boom, methods=["GET"], include_in_schema=False)
    labels = {"method": "GET", "route": route_path, "status": "500"}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as raw_client:
            before_err = metric_value(
                (
                    await raw_client.get(
                        "/metrics",
                        headers={"Authorization": "Bearer test-scraper-token"},
                    )
                ).text,
                "motorlane_http_errors_total",
                labels,
            )

            with caplog.at_level(logging.INFO, logger="app"):
                response = await raw_client.get(
                    route_path, headers={"Origin": "http://localhost:3000"}
                )

            assert response.status_code == 500
            assert response.json() == {"detail": "Internal server error"}
            assert "secret-boom-details" not in response.text
            assert response.headers["access-control-allow-origin"] == (
                "http://localhost:3000"
            )
            request_id = response.headers["x-request-id"]
            UUID(request_id)

            req_events = [
                json.loads(record.getMessage())
                for record in caplog.records
                if record.name == "app.requests"
            ]
            assert any(
                event["request_id"] == request_id
                and event["status"] == 500
                and event["level"] == "ERROR"
                and event["route"] == route_path
                for event in req_events
            )
            assert "secret-boom-details" not in json.dumps(req_events)

            after_err = metric_value(
                (
                    await raw_client.get(
                        "/metrics",
                        headers={"Authorization": "Bearer test-scraper-token"},
                    )
                ).text,
                "motorlane_http_errors_total",
                labels,
            )
            assert after_err == before_err + 1
    finally:
        app.router.routes = [
            route
            for route in app.router.routes
            if getattr(route, "path", None) != route_path
        ]


def test_json_log_formatter_and_configure_request_logging():
    app_logger = logging.getLogger("app")
    saved_handlers = list(app_logger.handlers)
    saved_level = app_logger.level
    saved_propagate = app_logger.propagate
    stream = StringIO()
    try:
        app_logger.handlers.clear()
        configure_request_logging()
        assert len(app_logger.handlers) == 1
        configure_request_logging()
        assert len(app_logger.handlers) == 1
        assert isinstance(app_logger.handlers[0].formatter, JsonLogFormatter)
        app_logger.handlers[0].setStream(stream)  # type: ignore[attr-defined]

        token = current_request_id.set("req-abc-123")
        try:
            try:
                raise ValueError("internal-detail")
            except ValueError:
                logging.getLogger("app.listings.photos").exception(
                    "Could not upload cover for car %s", 42
                )
            logging.getLogger("app.requests").info(
                json.dumps({"event": "http_request", "request_id": "req-abc-123"})
            )
        finally:
            current_request_id.reset(token)

        lines = stream.getvalue().strip().splitlines()
        assert len(lines) == 2
        app_event = json.loads(lines[0])
        assert app_event["level"] == "ERROR"
        assert app_event["logger"] == "app.listings.photos"
        assert app_event["message"] == "Could not upload cover for car 42"
        assert app_event["request_id"] == "req-abc-123"
        assert app_event["error_type"] == "ValueError"
        assert "internal-detail" not in lines[0]

        req_event = json.loads(lines[1])
        assert req_event == {"event": "http_request", "request_id": "req-abc-123"}
    finally:
        app_logger.handlers.clear()
        app_logger.handlers.extend(saved_handlers)
        app_logger.setLevel(saved_level)
        app_logger.propagate = saved_propagate
