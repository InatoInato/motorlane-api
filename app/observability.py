import json
import logging
import os
import sys
from datetime import UTC, datetime
from secrets import compare_digest
from time import perf_counter
from uuid import uuid4

from fastapi import HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Histogram, generate_latest
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("app.requests")
request_duration = Histogram(
    "motorlane_http_request_duration_seconds",
    "API request duration in seconds",
    ("method", "route", "status"),
)
PROBE_ROUTES = {"/health", "/ready", "/metrics"}
HTTP_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}


def configure_request_logging() -> None:
    if not logger.handlers:
        logger.addHandler(logging.StreamHandler(sys.stdout))
    logger.setLevel(logging.INFO)
    logger.propagate = False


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
            request_duration.labels(method, route, str(status)).observe(elapsed)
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
    if not token:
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
