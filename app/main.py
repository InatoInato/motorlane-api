import logging
import os
from asyncio import timeout
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.auth.routes import router as auth_router
from app.database import Database, engine, is_database_unavailable
from app.favorites.routes import router as favorites_router
from app.listings.routes import router as listings_router
from app.observability import (
    RequestMonitoring,
    UnhandledErrorMiddleware,
    configure_request_logging,
    metrics,
)

logger = logging.getLogger(__name__)


def _safe_sqlstate(error: BaseException) -> str | None:
    orig = getattr(error, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None)
    return str(sqlstate) if sqlstate else None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_request_logging()
    yield
    await engine.dispose()


app = FastAPI(
    title="Motorlane API",
    version="0.1.0",
    docs_url="/docs",
    lifespan=lifespan,
)

app.add_middleware(UnhandledErrorMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[os.getenv("WEB_ORIGIN", "http://localhost:3000")],
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)
app.add_middleware(RequestMonitoring)

app.include_router(auth_router)
app.include_router(favorites_router)
app.include_router(listings_router)


@app.exception_handler(DBAPIError)
@app.exception_handler(PoolTimeoutError)
async def database_failure(_request: Request, error: SQLAlchemyError) -> JSONResponse:
    if not is_database_unavailable(error):
        raise error
    logger.error(
        "Database unavailable (%s, sqlstate=%s)",
        type(error).__name__,
        _safe_sqlstate(error),
    )
    return JSONResponse(status_code=503, content={"detail": "Database unavailable"})


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready", responses={503: {"description": "Database unavailable"}})
async def ready(session: Database, response: Response) -> dict[str, str]:
    try:
        async with timeout(2):
            await session.execute(text("SELECT 1"))
    except (SQLAlchemyError, TimeoutError) as error:
        logger.warning(
            "Readiness check failed (%s, sqlstate=%s)",
            type(error).__name__,
            _safe_sqlstate(error),
        )
        response.status_code = 503
        return {"status": "unavailable"}
    return {"status": "ok"}


app.add_api_route("/metrics", metrics, methods=["GET"], include_in_schema=False)
