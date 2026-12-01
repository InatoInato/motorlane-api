import os
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
from psycopg import OperationalError as PsycopgOperationalError
from psycopg.errors import StatementCompletionUnknown
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase


def timeout_ms(name: str, default: int) -> int:
    message = f"{name} must be an integer from 1 to 2147483647"
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise ValueError(message) from None
    if not 1 <= value <= 2_147_483_647:
        raise ValueError(message)
    return value


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://motorlane:motorlane@localhost:5433/motorlane",
)
DB_LOCK_TIMEOUT_MS = timeout_ms("DB_LOCK_TIMEOUT_MS", 1000)
DB_STATEMENT_TIMEOUT_MS = timeout_ms("DB_STATEMENT_TIMEOUT_MS", 5000)
if DB_LOCK_TIMEOUT_MS >= DB_STATEMENT_TIMEOUT_MS:
    raise ValueError("DB_LOCK_TIMEOUT_MS must be less than DB_STATEMENT_TIMEOUT_MS")

url = make_url(DATABASE_URL)
options = url.normalized_query.get("options", (os.getenv("PGOPTIONS", ""),))
engine = create_async_engine(
    url,
    pool_pre_ping=True,
    connect_args={
        "options": " ".join(
            (
                *options,
                f"-c lock_timeout={DB_LOCK_TIMEOUT_MS}",
                f"-c statement_timeout={DB_STATEMENT_TIMEOUT_MS}",
            )
        ),
    },
)
Session = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def _is_database_connection_error(error: Exception) -> bool:
    if not isinstance(error, DBAPIError):
        return False
    if error.connection_invalidated:
        return True
    if not isinstance(error.orig, PsycopgOperationalError):
        return False

    sqlstate = error.orig.sqlstate
    if sqlstate is None:
        # libpq connection failures may have no server SQLSTATE.
        return error.statement is None
    return sqlstate.startswith("08") or sqlstate in {
        "53300",  # Too many connections
        "57P01",  # Admin shutdown
        "57P02",  # Crash shutdown
        "57P03",  # Cannot connect now
    }


def is_database_unavailable(error: Exception) -> bool:
    return (
        isinstance(error, PoolTimeoutError)
        or _is_database_connection_error(error)
        or (
            isinstance(error, DBAPIError)
            and getattr(error.orig, "sqlstate", None) in {"55P03", "57014"}
        )
    )


def is_database_commit_outcome_unknown(error: Exception) -> bool:
    return _is_database_connection_error(error) or (
        isinstance(error, DBAPIError)
        and isinstance(error.orig, StatementCompletionUnknown)
    )


async def get_session() -> AsyncIterator[AsyncSession]:
    # Every request owns its session; an unfinished transaction rolls back on close.
    async with Session() as session:
        yield session


Database = Annotated[AsyncSession, Depends(get_session)]
