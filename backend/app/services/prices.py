"""Read stored prices. Crop means commodity, and mandi means market."""

import datetime as dt
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Price
from app.schemas import (
    ComparisonItem,
    ComparisonResponse,
    CropListResponse,
    HistoryPoint,
    HistoryResponse,
    MandiItem,
    MandiListResponse,
    PriceQuote,
)


def list_crops(db: Session) -> CropListResponse | None:
    names = db.scalars(select(Price.commodity).distinct().order_by(Price.commodity)).all()
    if not names:
        return None
    return CropListResponse(data_date=_latest_date(db), crops=list(names))


def list_mandis(db: Session, state: str | None) -> MandiListResponse | None:
    filters = [Price.state == state] if state else []
    rows = db.execute(
        select(Price.market, Price.state, Price.district)
        .where(*filters)
        .distinct()
        .order_by(Price.market, Price.district, Price.state)
    ).all()
    if not rows:
        return None
    return MandiListResponse(
        data_date=_latest_date(db, filters),
        mandis=[
            MandiItem(mandi=market, state=row_state, district=district)
            for market, row_state, district in rows
        ],
    )


def latest_price(db: Session, crop: str, mandi: str) -> PriceQuote | None:
    filters = [Price.commodity == crop, Price.market == mandi]
    rows = _rows_on_latest_date(db, filters)
    if not rows:
        return None
    return _quote(min(rows, key=lambda row: _modal_rank(row.modal_price, row.variety)))


def price_history(db: Session, crop: str, mandi: str, days: int) -> HistoryResponse | None:
    """Return rows in the calendar window that ends on the latest stored date.

    ``days=1`` is that date only. The window does not use today's date.
    """
    filters = [Price.commodity == crop, Price.market == mandi]
    latest = _max_date(db, filters)
    if latest is None:
        return None
    start = latest - dt.timedelta(days=days - 1)
    rows = db.scalars(
        select(Price)
        .where(*filters, Price.date >= start, Price.date <= latest)
        .order_by(Price.date.asc(), Price.variety.asc())
    ).all()
    if not rows:
        return None
    points = [
        HistoryPoint(
            date=_as_date(row.date),
            variety=row.variety,
            min_price=row.min_price,
            max_price=row.max_price,
            modal_price=row.modal_price,
        )
        for row in rows
    ]
    return HistoryResponse(
        crop=crop,
        mandi=mandi,
        data_date=points[-1].date,
        prices=points,
    )


def compare_district(db: Session, crop: str, district: str) -> ComparisonResponse | None:
    rows = db.scalars(
        select(Price).where(Price.commodity == crop, Price.district == district)
    ).all()
    if not rows:
        return None
    grouped: dict[str, list[Price]] = {}
    for row in rows:
        grouped.setdefault(row.market, []).append(row)
    chosen: list[Price] = []
    for group in grouped.values():
        latest = max(_as_date(row.date) for row in group)
        same_day = [row for row in group if _as_date(row.date) == latest]
        chosen.append(min(same_day, key=lambda row: _modal_rank(row.modal_price, row.variety)))
    chosen.sort(key=lambda row: _modal_rank(row.modal_price, row.market))
    items = [
        ComparisonItem(
            mandi=row.market,
            variety=row.variety,
            date=_as_date(row.date),
            min_price=row.min_price,
            max_price=row.max_price,
            modal_price=row.modal_price,
        )
        for row in chosen
    ]
    return ComparisonResponse(
        crop=crop,
        district=district,
        data_date=max(item.date for item in items),
        mandis=items,
    )


def _quote(row: Price) -> PriceQuote:
    return PriceQuote(
        crop=row.commodity,
        mandi=row.market,
        state=row.state,
        district=row.district,
        variety=row.variety,
        date=_as_date(row.date),
        min_price=row.min_price,
        max_price=row.max_price,
        modal_price=row.modal_price,
    )


def _rows_on_latest_date(db: Session, filters: list[object]) -> list[Price]:
    latest = _max_date(db, filters)
    if latest is None:
        return []
    return list(db.scalars(select(Price).where(*filters, Price.date == latest)).all())


def _latest_date(db: Session, filters: list[object] | None = None) -> dt.date:
    latest = _max_date(db, filters or [])
    if latest is None:
        raise RuntimeError("Price rows have no market date.")
    return latest


def _max_date(db: Session, filters: list[object]) -> dt.date | None:
    value = db.scalar(select(Price.date).where(*filters).order_by(Price.date.desc()).limit(1))
    if value is None:
        return None
    return _as_date(value)


def _modal_rank(price: Decimal | None, tie: str) -> tuple[bool, Decimal, str]:
    """Sort highest modal price first. Missing modal prices sort last."""
    if price is None:
        return (True, Decimal(0), tie)
    return (False, -price, tie)


def _as_date(value: object) -> dt.date:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        return dt.date.fromisoformat(value[:10])
    raise RuntimeError("Stored price date could not be read.")
