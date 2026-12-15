"""Ingest completeness helpers for coverage reports and forecast/signal safety."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import IngestStateDay

COMPLETE = "complete"
PARTIAL = "partial"


def partial_dates_for_states(session: Session, states: set[str]) -> set[dt.date]:
    """Return market dates marked ``partial`` for any of the given states."""
    cleaned = {state.strip() for state in states if state and state.strip()}
    if not cleaned:
        return set()
    rows = session.scalars(
        select(IngestStateDay).where(
            IngestStateDay.state.in_(cleaned),
            IngestStateDay.status == PARTIAL,
        )
    ).all()
    return {_as_date(row.data_date) for row in rows}


def coverage_status(
    session: Session,
    *,
    data_date: dt.date,
    state: str,
) -> str | None:
    """Return ``complete``, ``partial``, or None when no ingest row exists."""
    row = session.scalar(
        select(IngestStateDay).where(
            IngestStateDay.data_date == data_date,
            IngestStateDay.state == state,
        )
    )
    if row is None:
        return None
    return row.status


def _as_date(value: dt.date | dt.datetime) -> dt.date:
    if isinstance(value, dt.datetime):
        return value.date()
    return value
