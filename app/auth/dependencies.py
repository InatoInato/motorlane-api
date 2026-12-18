import hashlib
import time
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.models import LoginSession, User
from app.database import Database

bearer = HTTPBearer(auto_error=False)


async def current_user(
    session: Database,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> User:
    if credentials is None or not credentials.credentials.strip():
        raise HTTPException(
            401, "Please sign in", headers={"WWW-Authenticate": "Bearer"}
        )
    token_hash = hashlib.sha256(credentials.credentials.encode()).hexdigest()
    login = await session.get(LoginSession, token_hash)
    if login is None or login.expires <= int(time.time()):
        raise HTTPException(
            401, "Please sign in", headers={"WWW-Authenticate": "Bearer"}
        )
    user = await session.get(User, login.user_id)
    if user is None:
        raise HTTPException(
            401, "Please sign in", headers={"WWW-Authenticate": "Bearer"}
        )
    return user


CurrentUser = Annotated[User, Depends(current_user)]
