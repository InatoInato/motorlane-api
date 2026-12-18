from typing import Annotated

from fastapi import APIRouter, Query, Response

from app.auth.dependencies import CurrentUser
from app.database import Database
from app.favorites import service
from app.listings.schemas import CarId, CarOutput

router = APIRouter(prefix="/favorites", tags=["favorites"])


@router.put("/{car_id}", status_code=204)
async def save(car_id: CarId, user: CurrentUser, session: Database) -> Response:
    await service.save_favorite(session, user.id, car_id)
    return Response(status_code=204)


@router.delete("/{car_id}", status_code=204)
async def remove(car_id: CarId, user: CurrentUser, session: Database) -> Response:
    await service.remove_favorite(session, user.id, car_id)
    return Response(status_code=204)


@router.get("/{car_id}")
async def status(
    car_id: CarId, user: CurrentUser, session: Database
) -> dict[str, bool]:
    return {"saved": await service.is_saved(session, user.id, car_id)}


@router.get("", response_model=list[CarOutput])
async def list_favorites(
    user: CurrentUser,
    session: Database,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=2_147_483_647)] = 0,
) -> list[CarOutput]:
    return await service.get_favorites(session, user.id, limit, offset)
