"""Read-only coverage_report script tests (temp SQLite only)."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.models import IngestStateDay, Price
from app.services.ingest_coverage import PARTIAL
from scripts.coverage_report import _print_report


def test_coverage_report_prints_status_and_missing_state_warning(
    session: Session,
    capsys: pytest.CaptureFixture[str],
) -> None:
    day = dt.date(2026, 12, 15)
    session.add(
        Price(
            date=day,
            state="Madhya Pradesh",
            district="Indore",
            market="Indore",
            commodity="Wheat",
            variety="Local",
            modal_price=Decimal("2100.00"),
            is_sample=False,
        )
    )
    session.add(
        IngestStateDay(
            data_date=day,
            state="Madhya Pradesh",
            pages=2,
            rows_fetched=1,
            status=PARTIAL,
            next_offset=200,
            updated_at=dt.datetime.now(dt.timezone.utc),
            message="capped",
        )
    )
    session.commit()

    _print_report(session, expected_states=["Madhya Pradesh", "Rajasthan"])
    output = capsys.readouterr().out
    assert "Madhya Pradesh" in output
    assert "partial" in output
    assert "fewer than INGEST_STATES" in output
    assert "Rajasthan" in output
