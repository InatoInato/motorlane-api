from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Car(Base):
    __tablename__ = "cars"
    # These checks also protect writes made outside the API.
    __table_args__ = (
        CheckConstraint("length(trim(make)) > 0", name="car_make_not_blank"),
        CheckConstraint("length(trim(model)) > 0", name="car_model_not_blank"),
        CheckConstraint("year BETWEEN 1886 AND 2100", name="car_year_range"),
        CheckConstraint("price >= 0", name="car_price_nonnegative"),
        CheckConstraint("milage >= 0", name="car_milage_nonnegative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    photo_key: Mapped[str | None] = mapped_column(String(255))
    make: Mapped[str] = mapped_column(String(80))
    model: Mapped[str] = mapped_column(String(80))
    year: Mapped[int]
    price: Mapped[int]
    milage: Mapped[int]
