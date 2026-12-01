import logging

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.listings import storage
from app.listings.models import Car
from app.listings.schemas import CarInput, CarOutput

logger = logging.getLogger(__name__)


def car_output(car: Car) -> CarOutput:
    output = CarOutput.model_validate(car)
    if car.photo_key:
        try:
            output.photo_url = storage.photo_url(car.photo_key)
        except (BotoCoreError, ClientError, KeyError):
            logger.exception("Could not sign cover for car %s", car.id)
    return output


async def listing_output(car: Car) -> CarOutput:
    if car.photo_key:
        return await run_in_threadpool(car_output, car)
    return CarOutput.model_validate(car)


async def listings_output(cars: list[Car]) -> list[CarOutput]:
    if any(car.photo_key for car in cars):
        return await run_in_threadpool(lambda: [car_output(car) for car in cars])
    return [CarOutput.model_validate(car) for car in cars]


async def owned_car(
    car_id: int, user_id: int, session: AsyncSession, *, lock: bool = False
) -> Car:
    query = select(Car).where(Car.id == car_id)
    car = await session.scalar(query.with_for_update() if lock else query)
    if car is None:
        raise HTTPException(404, "Car not found")
    if car.owner_id != user_id:
        raise HTTPException(403, "Only the seller can change this listing")
    return car


async def create_listing(session: AsyncSession, data: CarInput, user_id: int) -> Car:
    car = Car(**data.model_dump(), owner_id=user_id)
    session.add(car)
    await session.commit()
    return car


async def list_cars(session: AsyncSession, limit: int, offset: int) -> list[CarOutput]:
    # Stable ordering makes offset pagination predictable.
    cars = await session.scalars(
        select(Car).order_by(Car.id).limit(limit).offset(offset)
    )
    return await listings_output(list(cars))


async def find_car(car_id: int, session: AsyncSession) -> Car:
    car = await session.get(Car, car_id)
    if car is None:
        raise HTTPException(status_code=404, detail="Car not found")
    return car


async def update_listing(
    session: AsyncSession, car_id: int, data: CarInput, user_id: int
) -> CarOutput:
    car = await owned_car(car_id, user_id, session)
    for field, value in data.model_dump().items():
        setattr(car, field, value)
    await session.commit()
    return await listing_output(car)


async def delete_listing(session: AsyncSession, car_id: int, user_id: int) -> None:
    car = await owned_car(car_id, user_id, session, lock=True)
    key = car.photo_key
    await session.delete(car)
    await session.commit()
    if key:
        await run_in_threadpool(storage.delete_photo, key)
