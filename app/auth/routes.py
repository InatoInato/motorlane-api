from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from app.auth.dependencies import CurrentUser, bearer
from app.auth.service import create_account, create_session, revoke_session
from app.database import Database


class AuthRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def redact_validation_errors(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # Even a body-level error can carry the entire credentials payload.
                detail = [
                    {"loc": error["loc"], "msg": error["msg"], "type": error["type"]}
                    for error in exc.errors()
                ]
                return JSONResponse(status_code=422, content={"detail": detail})

        return redact_validation_errors


router = APIRouter(prefix="/auth", tags=["auth"], route_class=AuthRoute)


class Credentials(BaseModel):
    username: str = Field(pattern=r"^[a-zA-Z0-9_]{3,80}$")
    password: str = Field(min_length=8, max_length=128)


@router.post("/register", status_code=201)
async def register(data: Credentials, session: Database) -> dict:
    return await create_account(data.username, data.password, session)


@router.post("/login")
async def login(data: Credentials, session: Database) -> dict:
    return await create_session(data.username, data.password, session)


@router.get("/me")
async def me(user: CurrentUser) -> dict:
    return {"id": user.id, "username": user.username}


@router.post("/logout", status_code=204)
async def logout(
    user: CurrentUser,
    session: Database,
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
) -> None:
    await revoke_session(session, credentials.credentials)
