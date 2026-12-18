import hashlib
import hmac
import secrets
import time

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.auth.models import LoginSession, User


def password_hash(password: str, salt: str) -> str:
    return hashlib.scrypt(
        password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1
    ).hex()


async def create_account(username: str, password: str, session: AsyncSession) -> dict:
    salt = secrets.token_hex(16)
    digest = await run_in_threadpool(password_hash, password, salt)
    user = User(username=username.lower(), password_hash=f"{salt}:{digest}")
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "Username already exists") from None
    return {"id": user.id, "username": user.username}


async def create_session(username: str, password: str, session: AsyncSession) -> dict:
    user = await session.scalar(select(User).where(User.username == username.lower()))
    salt, expected = user.password_hash.split(":") if user else ("00" * 16, "")
    digest = await run_in_threadpool(password_hash, password, salt)
    if not hmac.compare_digest(digest, expected):
        raise HTTPException(401, "Invalid username or password")
    # Store only a digest so a database leak does not reveal usable sessions.
    token = secrets.token_urlsafe(32)
    session.add(
        LoginSession(
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
            user_id=user.id,  # type: ignore
            expires=int(time.time()) + 86400,
        )
    )
    await session.commit()
    return {"token": token, "id": user.id, "username": user.username}  # type: ignore


async def revoke_session(session: AsyncSession, token: str) -> None:
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    await session.execute(
        delete(LoginSession).where(LoginSession.token_hash == token_hash)
    )
    await session.commit()
