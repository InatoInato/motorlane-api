import logging
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException, UploadFile
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.database import is_database_commit_outcome_unknown, is_database_unavailable
from app.listings import storage
from app.listings.schemas import CarOutput
from app.listings.service import owned_car

logger = logging.getLogger(__name__)


async def replace_cover(
    session: AsyncSession, car_id: int, user_id: int, photo: UploadFile
) -> CarOutput:
    await owned_car(car_id, user_id, session)
    # Release the read transaction before decoding the image or calling S3.
    await session.rollback()
    data = await photo.read(storage.MAX_PHOTO_BYTES + 1)
    if len(data) > storage.MAX_PHOTO_BYTES:
        raise HTTPException(413, "Cover photos must be 5 MB or smaller")
    try:
        content_type = await run_in_threadpool(storage.image_content_type, data)
    except ValueError as error:
        raise HTTPException(415, str(error)) from error

    key = f"covers/{car_id}/{uuid4().hex}"
    try:
        url = await run_in_threadpool(storage.photo_url, key)
        await run_in_threadpool(storage.put_photo, key, data, content_type)
    except (BotoCoreError, ClientError, KeyError) as error:
        logger.exception("Could not upload cover for car %s", car_id)
        await run_in_threadpool(storage.delete_photo, key)
        raise HTTPException(503, "Photo storage is unavailable. Try again.") from error

    commit_started = False
    try:
        # Serialize swaps and recheck ownership in case the listing changed during upload.
        car = await owned_car(car_id, user_id, session, lock=True)
        old_key = car.photo_key
        car.photo_key = key
        await session.flush()
        commit_started = True
        await session.commit()
    except (SQLAlchemyError, HTTPException) as error:
        try:
            await session.rollback()
        finally:
            # An unconfirmed commit can leave the new key referenced.
            if not (commit_started and is_database_commit_outcome_unknown(error)):
                await run_in_threadpool(storage.delete_photo, key)
        if isinstance(error, HTTPException) or is_database_unavailable(error):
            raise
        logger.exception("Could not save cover for car %s", car_id)
        raise HTTPException(
            500, "Could not save the cover photo. Try again."
        ) from error

    if old_key:
        await run_in_threadpool(storage.delete_photo, old_key)
    return CarOutput.model_validate(car).model_copy(update={"photo_url": url})
