"""Read stored prices. Crop means commodity, and mandi means market."""

import datetime as dt
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Mandi, Price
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
from app.services.geo import haversine_km

# Latest price older than this many calendar days is treated as stale.
STALE_AFTER_DAYS = 3


def is_price_stale(market_date: dt.date, *, today: dt.date | None = None) -> bool:
    """True when ``market_date`` is more than ``STALE_AFTER_DAYS`` before today."""
    ref = today or dt.date.today()
    return (ref - market_date).days > STALE_AFTER_DAYS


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
            is_sample=bool(getattr(row, "is_sample", False)),
        )
        for row in rows
    ]
    data_date = points[-1].date
    return HistoryResponse(
        crop=crop,
        mandi=mandi,
        data_date=data_date,
        is_stale=is_price_stale(data_date),
        prices=points,
    )


def compare_district(
    db: Session,
    crop: str,
    district: str,
    *,
    origin_mandi: str | None = None,
) -> ComparisonResponse | None:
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

    origin = (
        _mandi_location(db, origin_mandi, district=district) if origin_mandi else None
    )
    items: list[ComparisonItem] = []
    for row in chosen:
        location = _mandi_location(db, row.market, district=row.district)
        latitude = location[0] if location else None
        longitude = location[1] if location else None
        coord_source = location[2] if location else None
        distance_km = None
        if origin is not None and latitude is not None and longitude is not None:
            distance_km = round(
                haversine_km(origin[0], origin[1], latitude, longitude),
                1,
            )
        items.append(
            ComparisonItem(
                mandi=row.market,
                variety=row.variety,
                date=_as_date(row.date),
                min_price=row.min_price,
                max_price=row.max_price,
                modal_price=row.modal_price,
                arrival_tonnes=row.arrival_tonnes,
                latitude=latitude,
                longitude=longitude,
                distance_km=distance_km,
                coord_source=coord_source,
                is_sample=bool(getattr(row, "is_sample", False)),
            )
        )
    return ComparisonResponse(
        crop=crop,
        district=district,
        data_date=max(item.date for item in items),
        origin_mandi=origin_mandi,
        mandis=items,
    )


def _mandi_location(
    db: Session,
    name: str,
    *,
    district: str | None = None,
) -> tuple[float, float, str | None] | None:
    """Return lat/lon/source from mandis. Missing coords stay null — never invented."""
    query = select(Mandi).where(Mandi.name == name)
    if district:
        query = query.where(Mandi.district == district)
    row = db.scalars(query.limit(1)).first()
    if row is None and district:
        row = db.scalars(select(Mandi).where(Mandi.name == name).limit(1)).first()
    if row is None:
        return None
    if row.latitude is None or row.longitude is None:
        return None
    return (float(row.latitude), float(row.longitude), _normalize_coord_source(row.coord_source))


def _normalize_coord_source(value: str | None) -> str | None:
    if value is None:
        return None
    raw = value.strip().casefold()
    if raw in {"exact", "market", "manual"}:
        return "exact"
    if raw in {"district_centre", "district_fallback", "district_center"}:
        return "district_centre"
    return value


def _quote(row: Price) -> PriceQuote:
    market_date = _as_date(row.date)
    return PriceQuote(
        crop=row.commodity,
        mandi=row.market,
        state=row.state,
        district=row.district,
        variety=row.variety,
        date=market_date,
        min_price=row.min_price,
        max_price=row.max_price,
        modal_price=row.modal_price,
        is_sample=bool(getattr(row, "is_sample", False)),
        is_stale=is_price_stale(market_date),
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
