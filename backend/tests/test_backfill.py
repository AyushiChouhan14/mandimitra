"""Backfill script tests with stubbed AGMARKNET clients. No live HTTP or hosted DB."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Price
from app.services.agmarknet import (
    AgmarknetPage,
    InsertMissingCounts,
    NormalizedPrice,
    insert_missing_records,
    normalize_record,
    price_unit_issue,
)
from scripts.backfill import compare_normalized_sets, run_backfill


def _price(**overrides: object) -> NormalizedPrice:
    values: dict[str, object] = {
        "date": dt.date(2026, 12, 10),
        "state": "Madhya Pradesh",
        "district": "Indore",
        "market": "Indore",
        "commodity": "Wheat",
        "variety": "Local",
        "min_price": Decimal("2000.00"),
        "max_price": Decimal("2200.00"),
        "modal_price": Decimal("2100.00"),
        "arrival_tonnes": None,
    }
    values.update(overrides)
    return NormalizedPrice(**values)


def _page(
    records: list[NormalizedPrice],
    *,
    total: int | None = None,
    offset: int = 0,
    rejected: int = 0,
) -> AgmarknetPage:
    return AgmarknetPage(
        records=tuple(records),
        rejected=rejected,
        total=total if total is not None else len(records),
        limit=max(len(records), 1),
        offset=offset,
    )


class StubClient:
    """Minimal PageClient: scripted ``fetch_page`` / ``fetch_json`` responses."""

    def __init__(
        self,
        pages: list[AgmarknetPage] | None = None,
        payloads: list[dict[str, Any]] | None = None,
    ) -> None:
        self.pages = list(pages or [])
        self.payloads = list(payloads or [])
        self.page_calls: list[dict[str, object]] = []
        self.json_calls: list[dict[str, object]] = []

    def fetch_page(
        self,
        *,
        limit: int,
        offset: int,
        state: str | None = None,
        on_date: dt.date | None = None,
    ) -> AgmarknetPage:
        self.page_calls.append(
            {"limit": limit, "offset": offset, "state": state, "on_date": on_date}
        )
        if not self.pages:
            return _page([], total=0, offset=offset)
        return self.pages.pop(0)

    def fetch_json(
        self,
        *,
        limit: int,
        offset: int,
        state: str | None = None,
        on_date: dt.date | None = None,
    ) -> dict[str, Any]:
        self.json_calls.append(
            {"limit": limit, "offset": offset, "state": state, "on_date": on_date}
        )
        if self.payloads:
            return self.payloads.pop(0)
        if self.pages:
            page = self.pages[0]
            return {
                "status": "ok",
                "total": page.total if page.total is not None else 0,
                "records": [],
            }
        return {"status": "ok", "total": 0, "records": []}


def _factory(session: Session) -> sessionmaker[Session]:
    return sessionmaker(bind=session.get_bind(), autoflush=False)


def _count_prices(session: Session) -> int:
    return int(session.scalar(select(func.count()).select_from(Price)) or 0)


def test_dry_run_writes_nothing(session: Session) -> None:
    day = dt.date(2026, 12, 10)
    row = _price(date=day)
    historical = StubClient(pages=[_page([row], total=1)])
    daily = StubClient(
        payloads=[
            {
                "status": "ok",
                "total": 1,
                "records": [
                    {
                        "state": "Madhya Pradesh",
                        "district": "Indore",
                        "market": "Indore",
                        "commodity": "Wheat",
                        "variety": "Local",
                        "arrival_date": "10/12/2026",
                        "modal_price": "2100",
                        "price_unit": "Rs/Quintal",
                    }
                ],
            }
        ]
    )
    # Historical comparison fetch
    daily.payloads.append(
        {
            "status": "ok",
            "total": 1,
            "records": [
                {
                    "State": "Madhya Pradesh",
                    "District": "Indore",
                    "Market": "Indore",
                    "Commodity": "Wheat",
                    "Variety": "Local",
                    "Arrival_Date": "10/12/2026",
                    "Modal_Price": "2100",
                    "Price_Unit": "Rs./Quintal",
                }
            ],
        }
    )

    before = _count_prices(session)
    summary = run_backfill(
        historical_client=historical,
        daily_client=daily,
        session_factory=_factory(session),
        start=day,
        end=day,
        states=["Madhya Pradesh"],
        commit=False,
        request_pause=0,
        sleep=lambda _d: None,
    )
    session.expire_all()
    assert summary["mode"] == "dry_run"
    assert summary["commit"] is False
    assert summary["fetched"] == 1
    assert summary["inserted"] == 1
    assert summary["skipped_duplicates"] == 0
    assert _count_prices(session) == before


def test_duplicates_skipped_keep_existing(session: Session) -> None:
    day = dt.date(2026, 12, 10)
    existing = Price(
        date=day,
        state="Madhya Pradesh",
        district="Indore",
        market="Indore",
        commodity="Wheat",
        variety="Local",
        min_price=Decimal("1900.00"),
        max_price=Decimal("1950.00"),
        modal_price=Decimal("1925.00"),
        is_sample=False,
    )
    session.add(existing)
    session.commit()

    incoming = _price(date=day, modal_price=Decimal("9999.00"))
    counts = insert_missing_records(session, [incoming, incoming], commit=True)
    assert counts == InsertMissingCounts(inserted=0, skipped_duplicates=2, rejected=0)

    row = session.scalar(
        select(Price).where(
            Price.date == day,
            Price.market == "Indore",
            Price.commodity == "Wheat",
            Price.variety == "Local",
        )
    )
    assert row is not None
    assert row.modal_price == Decimal("1925.00")
    assert row.is_sample is False
    assert _count_prices(session) == 1


def test_bad_rows_rejected(session: Session) -> None:
    good = _price(market="Good Mandi")
    bad_raw = {
        "state": "Madhya Pradesh",
        "district": "Indore",
        "market": "",
        "commodity": "Wheat",
        "variety": "Local",
        "arrival_date": "10/12/2026",
        "modal_price": "2100",
    }
    assert normalize_record(bad_raw) is None

    counts = insert_missing_records(session, [good, bad_raw], commit=True)
    assert counts.inserted == 1
    assert counts.rejected == 1
    assert counts.skipped_duplicates == 0

    stored = session.scalars(select(Price)).all()
    assert len(stored) == 1
    assert stored[0].market == "Good Mandi"
    assert stored[0].is_sample is False


def test_unit_mismatch_flagged() -> None:
    day = dt.date(2026, 12, 10)
    daily = [
        _price(date=day, market="Indore", modal_price=Decimal("2100.00")),
        _price(date=day, market="Ujjain", modal_price=Decimal("2000.00")),
    ]
    historical = [
        _price(date=day, market="Indore", modal_price=Decimal("2105.00")),
        _price(date=day, market="Ujjain", modal_price=Decimal("1990.00")),
    ]
    unit_note = price_unit_issue(
        {
            "State": "Madhya Pradesh",
            "Market": "Bhopal",
            "Commodity": "Wheat",
            "Arrival_Date": "10/12/2026",
            "Modal_Price": "100",
            "Price_Unit": "Rs/Kg",
        }
    )
    assert unit_note is not None
    assert "rupees per quintal" in unit_note

    report = compare_normalized_sets(
        compare_date=day,
        daily_records=daily,
        historical_records=historical,
        unit_issues=[f"historical: {unit_note}"],
    )
    assert report.unit_mismatch is True
    assert report.matching_keys == 2
    assert report.average_modal_diff is not None
    assert abs(report.average_modal_diff - 7.5) < 0.001
    assert any(note.startswith("FLAG: unit mismatch") for note in report.notes)


def test_insert_missing_dry_run_does_not_add_rows(session: Session) -> None:
    before = _count_prices(session)
    counts = insert_missing_records(session, [_price()], commit=False)
    assert counts.inserted == 1
    session.expire_all()
    assert _count_prices(session) == before
