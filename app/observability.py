import json
import logging
import os
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from secrets import compare_digest
from time import perf_counter
from uuid import uuid4

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("app.requests")
app_logger = logging.getLogger("app.errors")
current_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)

request_count = Counter(
    "motorlane_http_requests_total",
    "Total API requests",
    ("method", "route", "status"),
)
error_count = Counter(
    "motorlane_http_errors_total",
    "Total API error responses",
    ("method", "route", "status"),
)
request_duration = Histogram(
    "motorlane_http_request_duration_seconds",
    "API request duration in seconds",
    ("method", "route", "status"),
)
PROBE_ROUTES = {"/health", "/ready", "/metrics"}
HTTP_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}


class JsonLogFormatter(logging.Formatter):
    """Format application logs as single-line JSON with request correlation."""

    def format(self, record: logging.LogRecord) -> str:
        if record.name == logger.name:
            return record.getMessage()

        payload: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = current_request_id.get()
        if request_id is not None:
            payload["request_id"] = request_id
        if record.exc_info and record.exc_info[0] is not None:
            payload["error_type"] = record.exc_info[0].__name__
        return json.dumps(payload)


def configure_request_logging() -> None:
    app_root = logging.getLogger("app")
    if not app_root.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonLogFormatter())
        app_root.addHandler(handler)
    app_root.setLevel(logging.INFO)
    app_root.propagate = False


class UnhandledErrorMiddleware:
    """Catch unhandled HTTP exceptions inside CORS and RequestMonitoring."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def track_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, track_send)
        except Exception:
            if response_started:
                raise
            app_logger.exception("Unhandled error during request")
            response = JSONResponse(
                status_code=500, content={"detail": "Internal server error"}
            )
            await response(scope, receive, send)


class RequestMonitoring:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = perf_counter()
        request_id = uuid4().hex
        status: int | None = None
        token = current_request_id.set(request_id)

        async def send_response(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_response)
        except Exception:
            if status is None:
                status = 500
            raise
        finally:
            current_request_id.reset(token)
            if status is not None:
                self.record_request(scope, status, request_id, perf_counter() - started)

    @staticmethod
    def record_request(
        scope: Scope, status: int, request_id: str, elapsed: float
    ) -> None:
        # Route templates keep IDs and unknown paths out of logs and metric labels.
        route = getattr(scope.get("route"), "path", "unmatched")
        method = scope["method"]
        if method not in HTTP_METHODS:
            method = "OTHER"
        if route not in PROBE_ROUTES:
            labels = (method, route, str(status))
            request_count.labels(*labels).inc()
            request_duration.labels(*labels).observe(elapsed)
            if status >= 400:
                error_count.labels(*labels).inc()
        elif status < 400:
            return

        level = logging.ERROR if status >= 500 else logging.INFO
        logger.log(
            level,
            json.dumps(
                {
                    "timestamp": datetime.now(UTC).isoformat(),
                    "level": logging.getLevelName(level),
                    "event": "http_request",
                    "request_id": request_id,
                    "method": method,
                    "route": route,
                    "status": status,
                    "duration_ms": round(elapsed * 1000, 2),
                }
            ),
        )


def metrics(request: Request) -> Response:
    token = os.getenv("METRICS_TOKEN")
    if not token or not token.strip():
        raise HTTPException(404, "Not found")

    scheme, _, supplied = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not compare_digest(
        supplied.encode(), token.encode()
    ):
        raise HTTPException(
            401, "Metrics credentials required", headers={"WWW-Authenticate": "Bearer"}
        )
    return Response(
        generate_latest(),
        headers={"Content-Type": CONTENT_TYPE_LATEST, "Cache-Control": "no-store"},
    )
