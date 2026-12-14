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
from app.models import Price
from app.services.forecast import (
    UNRELIABLE_FORECAST_REASON,
    DailyPrice,
    baseline_forecast,
    build_signal,
    collecting_history_reason,
    evaluate_mae,
    forecast_price_range,
    load_daily_series,
    moving_average_trend_forecast,
)
from app.services.weather import ForecastDay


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


def _series(n: int = 40, start: float = 100.0, step: float = 0.5) -> list[DailyPrice]:
    rows: list[DailyPrice] = []
    day0 = dt.date(2024, 1, 1)
    for index in range(n):
        rows.append(
            DailyPrice(
                date=day0 + dt.timedelta(days=index),
                modal=start + index * step,
                arrival_tonnes=10.0 + (index % 4),
            )
        )
    return rows


def _seed_prices(session: Session, *, crop: str, mandi: str, n: int, start: float = 100.0) -> None:
    day0 = dt.date(2024, 3, 1)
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
                modal_price=Decimal(str(start + index)),
                arrival_tonnes=Decimal("12.000"),
            )
        )
    session.commit()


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


def test_signal_under_7_days_is_watch_without_forecast() -> None:
    series = _series(5)
    signal = build_signal(series, rain_days=None)
    assert signal.signal == "Watch"
    assert signal.confidence == "low"
    assert signal.forecast is None
    assert signal.history_days == 5
    assert signal.reasons == [collecting_history_reason(5)]
    assert all("slope" not in reason.casefold() for reason in signal.reasons)
    assert all(not reason.startswith("Trend:") for reason in signal.reasons)


def test_signal_7_to_29_watch_when_trend_weak() -> None:
    # ~2% rise over the window — below the 3% strong-trend threshold.
    series = _series(20, start=100.0, step=0.1)
    window_pct = (series[-1].modal - series[0].modal) / series[0].modal
    assert abs(window_pct) <= 0.03

    signal = build_signal(series, rain_days=None)
    assert signal.confidence == "low"
    assert signal.signal == "Watch"
    assert signal.forecast is not None
    assert any("only" in reason.casefold() for reason in signal.reasons)
    assert any("3%" in reason for reason in signal.reasons)


def test_signal_7_to_29_wait_on_strong_rise() -> None:
    series = _series(15, start=100.0, step=1.0)  # +14% over the window
    signal = build_signal(series, rain_days=None)
    assert signal.confidence == "low"
    assert signal.signal == "Wait"
    assert signal.forecast is not None
    assert any("strong rise" in reason.casefold() for reason in signal.reasons)


def test_signal_7_to_29_sell_on_strong_drop() -> None:
    series = _series(15, start=100.0, step=-1.0)  # -14% over the window
    signal = build_signal(series, rain_days=None)
    assert signal.confidence == "low"
    assert signal.signal == "Sell"
    assert signal.forecast is not None
    assert any("strong drop" in reason.casefold() for reason in signal.reasons)


def test_signal_30_plus_uses_normal_logic() -> None:
    series = _series(40)
    rain = [
        ForecastDay("2024-02-10", 30.0, 15.0, 80, 12.0),
        ForecastDay("2024-02-11", 30.0, 15.0, 10, 0.0),
        ForecastDay("2024-02-12", 30.0, 15.0, 10, 0.0),
    ]
    signal = build_signal(series, rain_days=rain)
    assert signal.history_days == 40
    assert signal.forecast is not None
    assert signal.signal in {"Sell", "Wait", "Watch"}
    assert any(reason.startswith("Trend:") for reason in signal.reasons)
    assert any("Rain" in reason for reason in signal.reasons)
    assert any("slope" in reason.casefold() or "mixed" in reason.casefold() for reason in signal.reasons)


def test_falls_back_to_baseline_volatility_when_model_mae_worse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    series = _series(40)
    last = series[-1].modal

    monkeypatch.setattr(
        "app.services.forecast.evaluate_mae",
        lambda _series, holdout_days=None: {
            "holdout_days": 8,
            "baseline_mae": 1.0,
            "model_mae": 4.0,
            "improvement_pct": -300.0,
            "winner": "baseline",
        },
    )

    forecast = forecast_price_range(series, horizon=7)
    assert forecast.method == "baseline_volatility"
    assert all(day.point == last for day in forecast.days)
    assert all(day.low < day.high for day in forecast.days)
    assert all(day.low <= day.point <= day.high for day in forecast.days)

    signal = build_signal(series, rain_days=None)
    assert signal.forecast is not None
    assert signal.forecast.method == "baseline_volatility"
    assert signal.confidence == "low"
    assert signal.reasons[0] == UNRELIABLE_FORECAST_REASON
    assert "volatility" in signal.confidence_note.casefold()


def test_evaluate_mae_prints_winner() -> None:
    summary = evaluate_mae(_series(50), holdout_days=8)
    assert summary["holdout_days"] == 8
    assert summary["baseline_mae"] >= 0
    assert summary["model_mae"] >= 0
    assert summary["winner"] in {"model", "baseline", "tie"}


def test_signal_route_null_forecast_under_7_days(
    session: Session,
    client: TestClient,
) -> None:
    _seed_prices(session, crop="Short Wheat", mandi="Short Mandi", n=4)

    import app.routes.market as market_routes

    original = market_routes.resolve_rain_for_mandi
    market_routes.resolve_rain_for_mandi = lambda _db, _mandi: None
    try:
        response = client.get(
            "/signal",
            params={"crop": "Short Wheat", "mandi": "Short Mandi"},
        )
    finally:
        market_routes.resolve_rain_for_mandi = original

    assert response.status_code == 200
    body = response.json()
    assert body["signal"] == "Watch"
    assert body["confidence"] == "low"
    assert body["forecast"] is None
    assert body["history_days"] == 4
    assert body["reasons"] == [collecting_history_reason(4)]


def test_load_daily_series_and_signal_route(
    session: Session,
    client: TestClient,
) -> None:
    _seed_prices(session, crop="Signal Wheat", mandi="Signal Mandi", n=35)

    series = load_daily_series(session, "Signal Wheat", "Signal Mandi")
    assert len(series) == 35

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
    assert body["signal"] in {"Sell", "Wait", "Watch"}
    assert body["confidence"] in {"low", "medium", "high"}
    assert body["forecast"] is not None
    assert len(body["forecast"]["days"]) == 7
    assert body["history_days"] == 35
