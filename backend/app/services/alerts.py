"""Create, list, delete, and evaluate price alerts."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Alert, Price
from app.schemas import AlertItem
from app.services.prices import is_price_stale, latest_price

DIRECTIONS = frozenset({"above", "below"})


class AlertValidationError(ValueError):
    """Raised when create-alert input fails validation."""


def create_alert(
    db: Session,
    *,
    crop: str,
    mandi: str,
    target_price: float,
    direction: str,
) -> Alert:
    crop_name = crop.strip()
    mandi_name = mandi.strip()
    direction_key = direction.strip().casefold()

    if not crop_name:
        raise AlertValidationError("crop must not be empty.")
    if not mandi_name:
        raise AlertValidationError("mandi must not be empty.")
    if direction_key not in DIRECTIONS:
        raise AlertValidationError('direction must be "above" or "below".')
    if not _positive_number(target_price):
        raise AlertValidationError("target_price must be a positive number.")
    if not _crop_exists(db, crop_name):
        raise AlertValidationError(f"No stored crop matching '{crop_name}'.")
    if not _mandi_exists(db, mandi_name):
        raise AlertValidationError(f"No stored mandi matching '{mandi_name}'.")

    # Prefer the exact stored spelling used on price rows.
    resolved_crop = _resolve_crop_name(db, crop_name) or crop_name
    resolved_mandi = _resolve_mandi_name(db, mandi_name) or mandi_name

    row = Alert(
        crop=resolved_crop,
        mandi=resolved_mandi,
        target_price=Decimal(str(round(float(target_price), 2))),
        direction=direction_key,
        created_at=dt.datetime.now(dt.timezone.utc),
        triggered_at=None,
        triggered_price=None,
        triggered_price_date=None,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def list_alerts(db: Session) -> tuple[list[AlertItem], list[AlertItem]]:
    rows = db.scalars(select(Alert).order_by(Alert.created_at.desc())).all()
    active: list[AlertItem] = []
    triggered: list[AlertItem] = []
    for row in rows:
        item = _to_item(row)
        if item.status == "active":
            active.append(item)
        else:
            triggered.append(item)
    return active, triggered


def delete_alert(db: Session, alert_id: int) -> bool:
    row = db.get(Alert, alert_id)
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def check_alerts(db: Session, *, today: dt.date | None = None) -> int:
    """Mark active alerts triggered when the latest usable modal crosses the target.

    Skips missing prices, sample rows (``is_sample``), and stale prices (``is_stale``).
    Returns how many alerts were newly triggered.
    """
    active = db.scalars(select(Alert).where(Alert.triggered_at.is_(None))).all()
    now = dt.datetime.now(dt.timezone.utc)
    count = 0
    for alert in active:
        quote = latest_price(db, alert.crop, alert.mandi)
        if quote is None or quote.modal_price is None:
            continue
        # Never fire on practice data or outdated market dates.
        if quote.is_sample or is_price_stale(quote.date, today=today):
            continue
        modal = float(quote.modal_price)
        target = float(alert.target_price)
        crossed = (
            (alert.direction == "above" and modal >= target)
            or (alert.direction == "below" and modal <= target)
        )
        if not crossed:
            continue
        alert.triggered_at = now
        alert.triggered_price = quote.modal_price
        alert.triggered_price_date = quote.date
        count += 1
    if count:
        db.commit()
    return count


def _to_item(row: Alert) -> AlertItem:
    status = "triggered" if row.triggered_at is not None else "active"
    return AlertItem(
        id=row.id,
        crop=row.crop,
        mandi=row.mandi,
        target_price=row.target_price,
        direction=row.direction,
        status=status,
        created_at=row.created_at,
        triggered_at=row.triggered_at,
        triggered_price=row.triggered_price,
        triggered_price_date=row.triggered_price_date,
    )


def _positive_number(value: float) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return number > 0 and number == number  # reject NaN


def _crop_exists(db: Session, name: str) -> bool:
    return _resolve_crop_name(db, name) is not None


def _mandi_exists(db: Session, name: str) -> bool:
    return _resolve_mandi_name(db, name) is not None


def _resolve_crop_name(db: Session, name: str) -> str | None:
    folded = name.casefold()
    crops = list(db.scalars(select(Price.commodity).distinct()).all())
    for crop in crops:
        if crop.casefold() == folded:
            return crop
    for crop in crops:
        if folded in crop.casefold() or crop.casefold() in folded:
            return crop
    return None


def _resolve_mandi_name(db: Session, name: str) -> str | None:
    folded = name.casefold()
    markets = list(db.scalars(select(Price.market).distinct()).all())
    for market in markets:
        if market.casefold() == folded:
            return market
    for market in markets:
        if folded in market.casefold() or market.casefold() in folded:
            return market
    return None
