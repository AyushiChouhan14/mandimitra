"""Schema tests for prices and mandis."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Mandi, Price


def _price(**overrides: object) -> Price:
    values: dict[str, object] = {
        "date": date(2026, 12, 1),
        "state": "Madhya Pradesh",
        "district": "Indore",
        "market": "Indore",
        "commodity": "Soyabean",
        "variety": "Yellow",
        "min_price": Decimal("4200.00"),
        "max_price": Decimal("4600.00"),
        "modal_price": Decimal("4400.00"),
        "arrival_tonnes": Decimal("15.500"),
    }
    values.update(overrides)
    return Price(**values)


def test_tables_have_expected_columns(session: Session) -> None:
    inspector = inspect(session.get_bind())
    price_columns = {column["name"] for column in inspector.get_columns("prices")}
    mandi_columns = {column["name"] for column in inspector.get_columns("mandis")}
    assert price_columns == {
        "id",
        "date",
        "state",
        "district",
        "market",
        "commodity",
        "variety",
        "min_price",
        "max_price",
        "modal_price",
        "arrival_tonnes",
        "is_sample",
    }
    assert mandi_columns == {
        "id",
        "name",
        "state",
        "district",
        "latitude",
        "longitude",
        "coord_source",
        "coord_checked",
    }
    unique = inspector.get_unique_constraints("prices")
    assert any(
        constraint["column_names"] == ["date", "market", "commodity", "variety"]
        for constraint in unique
    )


def test_duplicate_price_is_rejected(session: Session) -> None:
    session.add(_price())
    session.commit()
    session.add(_price())
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_same_market_on_another_day_is_stored(session: Session) -> None:
    session.add(_price())
    session.add(_price(date=date(2026, 12, 2)))
    session.commit()
    count = session.scalar(select(func.count()).select_from(Price))
    assert count == 2


def test_mandi_round_trip(session: Session) -> None:
    session.add(
        Mandi(
            name="Indore",
            state="Madhya Pradesh",
            district="Indore",
            latitude=22.72,
            longitude=75.86,
            coord_source="manual",
            coord_checked=True,
        )
    )
    session.commit()
    saved = session.scalars(select(Mandi)).one()
    assert saved.id is not None
    assert saved.name == "Indore"
    assert saved.latitude == pytest.approx(22.72)
    assert saved.longitude == pytest.approx(75.86)
    assert saved.coord_source == "manual"
    assert saved.coord_checked is True
