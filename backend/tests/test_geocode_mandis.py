"""Geocode script tests with a stubbed Open-Meteo client."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Mandi, Price
from scripts.geocode_mandis import (
    MarketKey,
    load_manual_coords,
    pick_india_result,
    run_geocode,
)


class StubGeocoder:
    def __init__(self, responses: dict[str, list[dict[str, object]]]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def search(self, name: str) -> list[dict[str, object]]:
        self.calls.append(name)
        return list(self.responses.get(name, []))


def _factory(session: Session) -> sessionmaker[Session]:
    return sessionmaker(bind=session.get_bind(), autoflush=False)


def _add_price(session: Session, market: str, district: str = "Indore", state: str = "Madhya Pradesh") -> None:
    session.add(
        Price(
            date=dt.date(2024, 3, 20),
            state=state,
            district=district,
            market=market,
            commodity="Wheat",
            variety="",
            min_price=Decimal("10"),
            max_price=Decimal("20"),
            modal_price=Decimal("15"),
            arrival_tonnes=None,
        )
    )


def test_pick_prefers_matching_admin1() -> None:
    results = [
        {
            "name": "Other",
            "latitude": 1.0,
            "longitude": 1.0,
            "country_code": "IN",
            "admin1": "Rajasthan",
        },
        {
            "name": "Indore",
            "latitude": 22.7,
            "longitude": 75.8,
            "country_code": "IN",
            "admin1": "Madhya Pradesh",
        },
    ]
    chosen = pick_india_result(results, state="Madhya Pradesh")
    assert chosen is not None
    assert chosen["name"] == "Indore"


def test_manual_csv_and_geocode_paths(session: Session, tmp_path: Path) -> None:
    _add_price(session, "Indore")
    _add_price(session, "Unknown Mandi", district="Ghost District")
    _add_price(session, "Already Fixed", district="Dewas")
    session.add(
        Mandi(
            name="Already Fixed",
            district="Dewas",
            state="Madhya Pradesh",
            latitude=22.9,
            longitude=76.0,
            coord_source="manual",
            coord_checked=True,
        )
    )
    session.commit()

    manual = tmp_path / "manual_coords.csv"
    manual.write_text(
        "market,district,state,latitude,longitude\n"
        "Hand Spot,Indore,Madhya Pradesh,22.1,75.1\n",
        encoding="utf-8",
    )
    # Also apply a manual row that is not in prices — still stored.
    loaded = load_manual_coords(manual)
    assert MarketKey("Hand Spot", "Indore", "Madhya Pradesh") in loaded

    client = StubGeocoder(
        {
            "Indore, Indore, Madhya Pradesh": [
                {
                    "name": "Indore",
                    "latitude": 22.72,
                    "longitude": 75.86,
                    "country_code": "IN",
                    "admin1": "Madhya Pradesh",
                }
            ],
            "Unknown Mandi, Ghost District, Madhya Pradesh": [],
            "Ghost District, Madhya Pradesh": [],
            "Ghost District": [],
        }
    )

    summary = run_geocode(
        session_factory=_factory(session),
        client=client,
        manual_path=manual,
    )

    assert summary.manual == 1
    assert summary.market_match == 1
    assert summary.district_fallback == 0
    assert summary.skipped_filled == 1
    assert summary.not_found == ["Unknown Mandi | Ghost District | Madhya Pradesh"]

    with _factory(session)() as db:
        indore = db.scalars(
            select(Mandi).where(Mandi.name == "Indore", Mandi.district == "Indore")
        ).one()
        assert indore.latitude == 22.72
        assert indore.coord_source == "market"
        assert indore.coord_checked is True

        hand = db.scalars(select(Mandi).where(Mandi.name == "Hand Spot")).one()
        assert hand.coord_source == "manual"
        assert hand.latitude == 22.1

        missing = db.scalars(select(Mandi).where(Mandi.name == "Unknown Mandi")).one()
        assert missing.latitude is None
        assert missing.coord_checked is True


def test_district_fallback_when_market_missing(session: Session, tmp_path: Path) -> None:
    _add_price(session, "Tiny Village", district="Ujjain")
    session.commit()
    client = StubGeocoder(
        {
            "Tiny Village, Ujjain, Madhya Pradesh": [],
            "Ujjain, Madhya Pradesh": [
                {
                    "name": "Ujjain",
                    "latitude": 23.18,
                    "longitude": 75.78,
                    "country_code": "IN",
                    "admin1": "Madhya Pradesh",
                }
            ],
        }
    )
    empty_manual = tmp_path / "manual_coords.csv"
    empty_manual.write_text(
        "market,district,state,latitude,longitude\n",
        encoding="utf-8",
    )
    summary = run_geocode(
        session_factory=_factory(session),
        client=client,
        manual_path=empty_manual,
    )
    assert summary.district_fallback == 1
    assert summary.market_match == 0
    with _factory(session)() as db:
        row = db.scalars(select(Mandi).where(Mandi.name == "Tiny Village")).one()
        assert row.coord_source == "district_fallback"
        assert row.latitude == 23.18
