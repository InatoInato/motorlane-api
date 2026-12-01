from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.favorites.models import Favorite
from app.listings.models import Car
from app.listings.schemas import CarOutput
from app.listings.service import listings_output


async def save_favorite(session: AsyncSession, user_id: int, car_id: int) -> None:
    # Lock the car against deletion until the favorite transaction commits.
    car = await session.scalar(
        select(Car.id)
        .where(Car.id == car_id)
        .with_for_update(key_share=True, read=True)
    )
    if car is None:
        raise HTTPException(404, "Car not found")
    await session.execute(
        insert(Favorite).values(user_id=user_id, car_id=car_id).on_conflict_do_nothing()
    )
    await session.commit()


async def remove_favorite(session: AsyncSession, user_id: int, car_id: int) -> None:
    await session.execute(
        delete(Favorite).where(Favorite.user_id == user_id, Favorite.car_id == car_id)
    )
    await session.commit()


async def is_saved(session: AsyncSession, user_id: int, car_id: int) -> bool:
    return await session.get(Favorite, (user_id, car_id)) is not None


async def get_favorites(
    session: AsyncSession, user_id: int, limit: int, offset: int
) -> list[CarOutput]:
    cars = await session.scalars(
        select(Car)
        .join(Favorite, Favorite.car_id == Car.id)
        .where(Favorite.user_id == user_id)
        .order_by(Favorite.created_at.desc(), Favorite.car_id.desc())
        .limit(limit)
        .offset(offset)
    )
    return await listings_output(list(cars))
