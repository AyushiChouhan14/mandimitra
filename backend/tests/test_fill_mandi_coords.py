"""Unit tests for fill_mandi_coords with a stub geocoder."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Mandi, Price
from scripts.fill_mandi_coords import normalize_coord_source, run_fill


class StubGeocoder:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def search(self, name: str) -> list[dict[str, object]]:
        self.calls.append(name)
        if "Indore" in name:
            return [
                {
                    "latitude": 22.72,
                    "longitude": 75.86,
                    "country_code": "IN",
                    "admin1": "Madhya Pradesh",
                }
            ]
        return []


def _price(market: str, district: str = "Indore") -> Price:
    return Price(
        date=dt.date(2024, 1, 1),
        state="Madhya Pradesh",
        district=district,
        market=market,
        commodity="Wheat",
        variety="Local",
        min_price=Decimal("100"),
        max_price=Decimal("120"),
        modal_price=Decimal("110"),
    )


def test_normalize_coord_source() -> None:
    assert normalize_coord_source("market") == "exact"
    assert normalize_coord_source("manual") == "exact"
    assert normalize_coord_source("district_fallback") == "district_centre"
    assert normalize_coord_source("exact") == "exact"


def test_run_fill_ensures_rows_and_labels(session: Session) -> None:
    session.add_all(
        [
            _price("Ghost Mandi"),
            _price("Known Mandi"),
            _price("District Only"),
            Mandi(
                name="Known Mandi",
                state="Madhya Pradesh",
                district="Indore",
                latitude=22.7,
                longitude=75.8,
                coord_source="market",
                coord_checked=True,
            ),
        ]
    )
    session.commit()

    factory = sessionmaker(bind=session.get_bind(), autoflush=False)
    summary = run_fill(session_factory=factory, client=StubGeocoder())

    assert summary.ensured_rows >= 2
    assert summary.district_centre == 2
    assert summary.remapped == 1

    with factory() as db:
        ghost = db.scalars(select(Mandi).where(Mandi.name == "Ghost Mandi")).one()
        assert ghost.latitude == 22.72
        assert ghost.coord_source == "district_centre"

        known = db.scalars(select(Mandi).where(Mandi.name == "Known Mandi")).one()
        assert known.coord_source == "exact"

        district_only = db.scalars(select(Mandi).where(Mandi.name == "District Only")).one()
        assert district_only.coord_source == "district_centre"
        assert district_only.latitude == 22.72
