"""Unit tests for baseline / MA forecasts and trade signals."""

from __future__ import annotations

import datetime as dt
from collections.abc import Generator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.db import get_db
from app.main import app
from app.models import IngestStateDay, Price
from app.services.forecast import (
    DailyPrice,
    baseline_forecast,
    build_signal,
    evaluate_mae,
    forecast_price_range,
    load_daily_series,
    moving_average_trend_forecast,
)
from app.services.ingest_coverage import PARTIAL


@pytest.fixture
def client(session: Session) -> Generator[TestClient, None, None]:
    bind = session.get_bind()
    factory = sessionmaker(bind=bind, autoflush=False)

    def override_db() -> Generator[Session, None, None]:
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _series(
    n: int = 40,
    start: float = 100.0,
    step: float = 0.5,
    *,
    end: dt.date | None = None,
    is_sample: bool = False,
) -> list[DailyPrice]:
    """Build a synthetic series ending on ``end`` (default: today)."""
    last_day = end or dt.date.today()
    day0 = last_day - dt.timedelta(days=n - 1)
    rows: list[DailyPrice] = []
    for index in range(n):
        rows.append(
            DailyPrice(
                date=day0 + dt.timedelta(days=index),
                modal=start + index * step,
                arrival_tonnes=10.0 + (index % 4),
                is_sample=is_sample,
            )
        )
    return rows


def _seed_prices(
    session: Session,
    *,
    crop: str,
    mandi: str,
    n: int,
    start: float = 100.0,
    step: float = 1.0,
    end: dt.date | None = None,
    is_sample: bool = False,
) -> None:
    last_day = end or dt.date.today()
    day0 = last_day - dt.timedelta(days=n - 1)
    for index in range(n):
        session.add(
            Price(
                date=day0 + dt.timedelta(days=index),
                state="Madhya Pradesh",
                district="Indore",
                market=mandi,
                commodity=crop,
                variety="Local",
                min_price=Decimal("90.00"),
                max_price=Decimal("110.00"),
                modal_price=Decimal(str(round(start + index * step, 2))),
                arrival_tonnes=Decimal("12.000"),
                is_sample=is_sample,
            )
        )
    session.commit()


def test_load_daily_series_skips_partial_ingest_dates(session: Session) -> None:
    """Incomplete ingest days must not appear as a sudden price drop."""
    from sqlalchemy import select

    end = dt.date.today()
    _seed_prices(session, crop="Wheat", mandi="Indore", n=5, start=100.0, step=1.0, end=end)
    # Make the latest day look like a crash, but mark that state-day partial.
    latest_row = session.scalar(
        select(Price).where(Price.market == "Indore", Price.date == end)
    )
    assert latest_row is not None
    latest_row.modal_price = Decimal("10.00")
    session.add(
        IngestStateDay(
            data_date=end,
            state="Madhya Pradesh",
            pages=1,
            rows_fetched=10,
            status=PARTIAL,
            next_offset=200,
            updated_at=dt.datetime.now(dt.timezone.utc),
            message="capped",
        )
    )
    session.commit()

    series = load_daily_series(session, "Wheat", "Indore")
    assert end not in {point.date for point in series}
    assert len(series) == 4
    signal = build_signal(series, rain_days=None, today=end)
    assert signal.data_date == end - dt.timedelta(days=1)


def test_baseline_tomorrow_equals_today() -> None:
    series = _series(5)
    forecast = baseline_forecast(series, horizon=7)
    assert forecast.method == "baseline"
    assert len(forecast.days) == 7
    assert all(day.point == series[-1].modal for day in forecast.days)
    assert forecast.range_low == series[-1].modal
    assert forecast.range_high == series[-1].modal


def test_moving_average_trend_returns_range() -> None:
    series = _series(40)
    forecast = moving_average_trend_forecast(series, horizon=7)
    assert forecast.method == "moving_average_trend"
    assert len(forecast.days) == 7
    assert forecast.range_low <= min(day.low for day in forecast.days)
    assert forecast.range_high >= max(day.high for day in forecast.days)
    assert all(day.low <= day.point <= day.high for day in forecast.days)
    assert forecast.range_low < forecast.range_high


def test_signal_stale_data_is_watch() -> None:
    # 20 days of history, but latest market date is 5 days old → stale.
    series = _series(20, start=100.0, step=1.0, end=dt.date.today() - dt.timedelta(days=5))
    signal = build_signal(series, rain_days=None)
    assert signal.signal == "Watch"
    assert signal.confidence == "low"
    assert signal.is_stale is True
    assert signal.forecast is None
    assert signal.expected_range_low is None
    assert any("old" in reason.en.casefold() for reason in signal.reasons)
    assert any("पुराना" in reason.hi for reason in signal.reasons)


def test_signal_short_history_is_watch() -> None:
    series = _series(10, start=100.0, step=2.0)  # clear rise, but < 14 days
    signal = build_signal(series, rain_days=None)
    assert signal.signal == "Watch"
    assert signal.confidence == "low"
    assert signal.is_stale is False
    assert signal.forecast is None
    assert signal.history_days == 10
    assert any("14" in reason.en for reason in signal.reasons)


def test_signal_sample_only_is_watch() -> None:
    series = _series(30, start=100.0, step=2.0, is_sample=True)
    signal = build_signal(series, rain_days=None)
    assert signal.signal == "Watch"
    assert signal.confidence == "low"
    assert signal.history_days == 0
    assert any("sample" in reason.en.casefold() for reason in signal.reasons)


def test_signal_clear_uptrend_is_wait() -> None:
    # Steady rise: last well above 30-day average with positive slope.
    series = _series(40, start=100.0, step=2.0)
    signal = build_signal(series, rain_days=None)
    assert signal.is_stale is False
    assert signal.history_days == 40
    assert signal.signal == "Wait"
    assert signal.expected_range_low is not None
    assert signal.expected_range_high is not None
    assert signal.expected_range_low < signal.expected_range_high
    assert any("above the 30-day" in reason.en.casefold() for reason in signal.reasons)


def test_signal_clear_downtrend_is_sell() -> None:
    series = _series(40, start=200.0, step=-2.0)
    signal = build_signal(series, rain_days=None)
    assert signal.is_stale is False
    assert signal.signal == "Sell"
    assert signal.expected_range_low is not None
    assert signal.expected_range_high is not None
    assert any("below the 30-day" in reason.en.casefold() for reason in signal.reasons)


def test_evaluate_mae_compares_model_to_baseline() -> None:
    summary = evaluate_mae(_series(50), holdout_days=8)
    assert summary["holdout_days"] == 8
    assert summary["baseline_mae"] >= 0
    assert summary["model_mae"] >= 0
    assert summary["winner"] in {"model", "baseline", "tie"}


def test_evaluate_mae_refuses_short_history() -> None:
    with pytest.raises(ValueError, match="Not enough history"):
        evaluate_mae(_series(5))


def test_signal_route_stale_and_short(
    session: Session,
    client: TestClient,
) -> None:
    import app.routes.market as market_routes

    original = market_routes.resolve_rain_for_mandi
    market_routes.resolve_rain_for_mandi = lambda _db, _mandi: None
    try:
        _seed_prices(
            session,
            crop="Stale Wheat",
            mandi="Stale Mandi",
            n=20,
            end=dt.date.today() - dt.timedelta(days=5),
        )
        stale = client.get(
            "/signal",
            params={"crop": "Stale Wheat", "mandi": "Stale Mandi"},
        )
        assert stale.status_code == 200
        stale_body = stale.json()
        assert stale_body["signal"] == "Watch"
        assert stale_body["confidence"] == "low"
        assert stale_body["is_stale"] is True
        assert stale_body["expected_range_low"] is None
        assert stale_body["reasons"][0]["en"]
        assert stale_body["reasons"][0]["hi"]

        _seed_prices(
            session,
            crop="Short Wheat",
            mandi="Short Mandi",
            n=8,
        )
        short = client.get(
            "/signal",
            params={"crop": "Short Wheat", "mandi": "Short Mandi"},
        )
        assert short.status_code == 200
        short_body = short.json()
        assert short_body["signal"] == "Watch"
        assert short_body["confidence"] == "low"
        assert short_body["history_days"] == 8
        assert short_body["forecast"] is None
    finally:
        market_routes.resolve_rain_for_mandi = original


def test_signal_route_uptrend(
    session: Session,
    client: TestClient,
) -> None:
    _seed_prices(
        session,
        crop="Signal Wheat",
        mandi="Signal Mandi",
        n=40,
        start=100.0,
        step=2.0,
    )
    series = load_daily_series(session, "Signal Wheat", "Signal Mandi")
    assert len(series) == 40

    import app.routes.market as market_routes

    original = market_routes.resolve_rain_for_mandi
    market_routes.resolve_rain_for_mandi = lambda _db, _mandi: None
    try:
        response = client.get(
            "/signal",
            params={"crop": "Signal Wheat", "mandi": "Signal Mandi"},
        )
    finally:
        market_routes.resolve_rain_for_mandi = original

    assert response.status_code == 200
    body = response.json()
    assert body["signal"] == "Wait"
    assert body["expected_range_low"] < body["expected_range_high"]
    assert body["forecast"] is not None
    assert len(body["forecast"]["days"]) == 7
    assert body["history_days"] == 40


def test_forecast_price_range_uses_simple_model() -> None:
    forecast = forecast_price_range(_series(30), horizon=7)
    assert forecast.method == "moving_average_trend"
    assert forecast.range_low < forecast.range_high
