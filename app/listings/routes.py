from typing import Annotated

from fastapi import APIRouter, File, Query, Response, UploadFile

from app.auth.dependencies import CurrentUser
from app.database import Database
from app.listings import service
from app.listings.models import Car
from app.listings.photos import replace_cover
from app.listings.schemas import CarId, CarInput, CarOutput, ErrorResponse

router = APIRouter()
NOT_FOUND = {404: {"model": ErrorResponse, "description": "Car not found"}}


@router.put("/cars/{car_id}/photo", response_model=CarOutput)
async def upload_photo(
    car_id: CarId,
    user: CurrentUser,
    session: Database,
    photo: Annotated[UploadFile, File()],
) -> CarOutput:
    return await replace_cover(session, car_id, user.id, photo)


@router.post("/cars", response_model=CarOutput, status_code=201)
async def create_car(
    data: CarInput, session: Database, response: Response, user: CurrentUser
) -> Car:
    car = await service.create_listing(session, data, user.id)
    response.headers["Location"] = f"/cars/{car.id}"
    return car


@router.get("/cars", response_model=list[CarOutput])
async def list_cars(
    session: Database,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=2_147_483_647)] = 0,
) -> list[CarOutput]:
    return await service.list_cars(session, limit, offset)


@router.get("/cars/{car_id}", response_model=CarOutput, responses=NOT_FOUND)
async def get_car(car_id: CarId, session: Database) -> CarOutput:
    return await service.listing_output(await service.find_car(car_id, session))


@router.put("/cars/{car_id}", response_model=CarOutput, responses=NOT_FOUND)
async def replace_car(
    car_id: CarId, data: CarInput, session: Database, user: CurrentUser
) -> CarOutput:
    return await service.update_listing(session, car_id, data, user.id)


@router.delete("/cars/{car_id}", status_code=204, responses=NOT_FOUND)
async def delete_car(car_id: CarId, session: Database, user: CurrentUser) -> Response:
    await service.delete_listing(session, car_id, user.id)
    return Response(status_code=204)
