"""Price range forecasts and Sell / Wait / Watch signals.

Never invents stored prices. Forecasts are model outputs from observed history
and are informational only — not guaranteed financial outcomes.
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Mandi, Price
from app.services.weather import ForecastDay, WeatherError, fetch_forecast, rain_warning_for

SignalKind = Literal["Sell", "Wait", "Watch"]
ConfidenceLevel = Literal["low", "medium", "high"]
MethodName = Literal["baseline", "baseline_volatility", "moving_average_trend", "lightgbm"]

UNRELIABLE_FORECAST_REASON = "Not enough history for a reliable forecast yet."

HORIZON_DAYS = 7
MIN_FORECAST_DAYS = 7
LOW_HISTORY_DAYS = 30
STRONG_TREND_PCT = 0.03
LIGHTGBM_MIN_DAYS = 60
HOLD_FRACTION = 0.2


def collecting_history_reason(history_days: int) -> str:
    return (
        f"Still collecting price history (only {history_days} days). "
        "Check back soon."
    )


@dataclass(frozen=True)
class DailyPrice:
    date: dt.date
    modal: float
    arrival_tonnes: float | None = None


@dataclass(frozen=True)
class DayRange:
    date: dt.date
    point: float
    low: float
    high: float


@dataclass(frozen=True)
class PriceForecast:
    method: MethodName
    days: list[DayRange]
    range_low: float
    range_high: float


@dataclass(frozen=True)
class TradeSignal:
    signal: SignalKind
    confidence: ConfidenceLevel
    confidence_note: str
    reasons: list[str]
    forecast: PriceForecast | None
    history_days: int
    data_date: dt.date


def load_daily_series(db: Session, crop: str, mandi: str) -> list[DailyPrice]:
    """One modal price per market date (highest modal wins when varieties collide)."""
    rows = db.scalars(
        select(Price)
        .where(Price.commodity == crop, Price.market == mandi)
        .order_by(Price.date.asc(), Price.variety.asc())
    ).all()
    by_date: dict[dt.date, DailyPrice] = {}
    for row in rows:
        if row.modal_price is None:
            continue
        day = _as_date(row.date)
        modal = float(row.modal_price)
        arrival = float(row.arrival_tonnes) if row.arrival_tonnes is not None else None
        existing = by_date.get(day)
        if existing is None or modal >= existing.modal:
            by_date[day] = DailyPrice(date=day, modal=modal, arrival_tonnes=arrival)
    return [by_date[key] for key in sorted(by_date)]


def baseline_forecast(series: list[DailyPrice], *, horizon: int = HORIZON_DAYS) -> PriceForecast:
    """Naive baseline: tomorrow (and each horizon day) equals the last observed price."""
    if not series:
        raise ValueError("Need at least one observed price for the baseline forecast.")
    last = series[-1]
    days = [
        DayRange(
            date=last.date + dt.timedelta(days=offset),
            point=last.modal,
            low=last.modal,
            high=last.modal,
        )
        for offset in range(1, horizon + 1)
    ]
    return PriceForecast(
        method="baseline",
        days=days,
        range_low=last.modal,
        range_high=last.modal,
    )


def moving_average_trend_forecast(
    series: list[DailyPrice],
    *,
    horizon: int = HORIZON_DAYS,
) -> PriceForecast:
    """7-day and 30-day moving averages plus a short linear trend → 7-day range."""
    if len(series) < 2:
        return baseline_forecast(series, horizon=horizon)

    values = [point.modal for point in series]
    last = series[-1]
    ma7 = _mean(values[-7:])
    ma30 = _mean(values[-30:]) if len(values) >= 7 else _mean(values)
    slope = _daily_slope(values[-14:])
    residual = _std([values[i] - values[i - 1] for i in range(1, len(values))])
    band = max(residual * 1.5, abs(ma7 - ma30) * 0.5, last.modal * 0.02)

    # Blend last price toward the nearer MA, then walk the slope forward.
    anchor = 0.5 * last.modal + 0.3 * ma7 + 0.2 * ma30
    days: list[DayRange] = []
    for offset in range(1, horizon + 1):
        point = anchor + slope * offset
        point = max(point, 0.0)
        low = max(point - band, 0.0)
        high = point + band
        days.append(
            DayRange(
                date=last.date + dt.timedelta(days=offset),
                point=round(point, 2),
                low=round(low, 2),
                high=round(high, 2),
            )
        )
    return PriceForecast(
        method="moving_average_trend",
        days=days,
        range_low=min(day.low for day in days),
        range_high=max(day.high for day in days),
    )


def lightgbm_forecast(
    series: list[DailyPrice],
    *,
    horizon: int = HORIZON_DAYS,
) -> PriceForecast | None:
    """Fit a small LightGBM regressor when history is long enough. Returns None if unavailable."""
    if len(series) < LIGHTGBM_MIN_DAYS:
        return None
    try:
        import lightgbm as lgb
        import numpy as np
    except (ImportError, OSError):
        # OSError: native lib missing (e.g. libomp on macOS). Fall back quietly.
        return None

    frame = _feature_rows(series)
    if len(frame) < 40:
        return None

    feature_names = [
        "lag1",
        "lag7",
        "ma7",
        "ma30",
        "trend",
        "dow",
        "doy",
    ]
    x = np.array([[row[name] for name in feature_names] for row in frame], dtype=float)
    y = np.array([row["target"] for row in frame], dtype=float)
    split = max(int(len(frame) * 0.8), len(frame) - 14)
    train_x, train_y = x[:split], y[:split]
    if len(train_x) < 30:
        return None

    model = lgb.LGBMRegressor(
        n_estimators=80,
        learning_rate=0.05,
        num_leaves=15,
        min_child_samples=5,
        verbosity=-1,
    )
    model.fit(train_x, train_y)

    history = [point.modal for point in series]
    last_date = series[-1].date
    residual = _std([history[i] - history[i - 1] for i in range(1, len(history))])
    band = max(residual * 1.5, history[-1] * 0.02)
    days: list[DayRange] = []
    working = list(history)
    for offset in range(1, horizon + 1):
        feats = _features_from_values(working, last_date + dt.timedelta(days=offset))
        point = float(model.predict([feats])[0])
        point = max(point, 0.0)
        working.append(point)
        days.append(
            DayRange(
                date=last_date + dt.timedelta(days=offset),
                point=round(point, 2),
                low=round(max(point - band, 0.0), 2),
                high=round(point + band, 2),
            )
        )
    return PriceForecast(
        method="lightgbm",
        days=days,
        range_low=min(day.low for day in days),
        range_high=max(day.high for day in days),
    )


def baseline_volatility_forecast(
    series: list[DailyPrice],
    *,
    horizon: int = HORIZON_DAYS,
) -> PriceForecast:
    """Centered on the last price: last ± recent day-to-day volatility."""
    if not series:
        raise ValueError("Need at least one observed price for the volatility baseline.")
    last = series[-1]
    values = [point.modal for point in series]
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    band = max(_std(changes[-14:]), last.modal * 0.02, 1.0)
    days = [
        DayRange(
            date=last.date + dt.timedelta(days=offset),
            point=round(last.modal, 2),
            low=round(max(last.modal - band, 0.0), 2),
            high=round(last.modal + band, 2),
        )
        for offset in range(1, horizon + 1)
    ]
    return PriceForecast(
        method="baseline_volatility",
        days=days,
        range_low=min(day.low for day in days),
        range_high=max(day.high for day in days),
    )


def model_beats_baseline(series: list[DailyPrice]) -> bool | None:
    """True when walk-forward model MAE is strictly better than baseline.

    Returns None when there is not enough history to compare.
    """
    if len(series) < 10:
        return None
    summary = evaluate_mae(series)
    return float(summary["model_mae"]) < float(summary["baseline_mae"])


def forecast_price_range(series: list[DailyPrice], *, horizon: int = HORIZON_DAYS) -> PriceForecast:
    """Prefer LightGBM / MA+trend only when walk-forward MAE beats baseline."""
    if len(series) < 2:
        return baseline_forecast(series, horizon=horizon)

    comparison = model_beats_baseline(series)
    if comparison is False:
        return baseline_volatility_forecast(series, horizon=horizon)

    boosted = lightgbm_forecast(series, horizon=horizon)
    if boosted is not None:
        return boosted
    return moving_average_trend_forecast(series, horizon=horizon)


def build_signal(
    series: list[DailyPrice],
    *,
    rain_days: list[ForecastDay] | None = None,
    horizon: int = HORIZON_DAYS,
) -> TradeSignal:
    """Build Sell / Wait / Watch from trend, seasonality, arrivals, and rain."""
    if not series:
        raise ValueError("Need stored prices to build a signal.")

    history_days = len(series)
    data_date = series[-1].date
    values = [point.modal for point in series]
    first = values[0]
    last = values[-1]
    window_change_pct = ((last - first) / first) if first else 0.0

    # History guards run before trend slope / model scoring.

    # < 7 days: Watch only — no forecast, no slope.
    if history_days < MIN_FORECAST_DAYS:
        return TradeSignal(
            signal="Watch",
            confidence="low",
            confidence_note=(
                f"Only {history_days} days of history "
                f"(< {MIN_FORECAST_DAYS}); confidence is low."
            ),
            reasons=[collecting_history_reason(history_days)],
            forecast=None,
            history_days=history_days,
            data_date=data_date,
        )

    # 7–29 days: Sell/Wait only on a strong window price change; confidence low.
    if history_days < LOW_HISTORY_DAYS:
        forecast = forecast_price_range(series, horizon=horizon)
        reasons: list[str] = []
        if forecast.method == "baseline_volatility":
            reasons.append(UNRELIABLE_FORECAST_REASON)

        confidence: ConfidenceLevel = "low"
        confidence_note = (
            f"Only {history_days} days of history (< {LOW_HISTORY_DAYS}); "
            "confidence is low."
        )
        if forecast.method == "baseline_volatility":
            confidence_note = (
                f"Model walk-forward MAE did not beat baseline ({history_days} days); "
                "using current price ± recent volatility. Confidence is low."
            )

        strong = abs(window_change_pct) > STRONG_TREND_PCT
        if strong and window_change_pct > 0:
            signal: SignalKind = "Wait"
            reasons.append(
                f"Trend: strong rise over the window "
                f"({window_change_pct * 100:+.1f}% from first to last price)."
            )
        elif strong and window_change_pct < 0:
            signal = "Sell"
            reasons.append(
                f"Trend: strong drop over the window "
                f"({window_change_pct * 100:+.1f}% from first to last price)."
            )
        else:
            signal = "Watch"
            reasons.append(
                f"Trend: change over the window is only "
                f"{window_change_pct * 100:+.1f}% "
                f"(need more than {STRONG_TREND_PCT * 100:.0f}% for Sell/Wait)."
            )

        reasons.append(_arrivals_hint(series)["text"])
        reasons.append(_rain_hint(rain_days)["text"])
        return TradeSignal(
            signal=signal,
            confidence=confidence,
            confidence_note=confidence_note,
            reasons=reasons,
            forecast=forecast,
            history_days=history_days,
            data_date=data_date,
        )

    # ≥ 30 days: normal scoring (includes MAE → baseline_volatility fallback).
    forecast = forecast_price_range(series, horizon=horizon)
    ma7 = _mean(values[-7:])
    ma30 = _mean(values[-min(30, len(values)) :])
    slope = _daily_slope(values[-14:])
    expected = forecast.days[-1].point if forecast.days else last
    outlook_change_pct = ((expected - last) / last) if last else 0.0

    reasons = []
    if forecast.method == "baseline_volatility":
        reasons.append(UNRELIABLE_FORECAST_REASON)
        confidence = "low"
        confidence_note = (
            f"Model walk-forward MAE did not beat baseline for this series "
            f"({history_days} days); using current price ± recent volatility. "
            "Confidence is low."
        )
    else:
        confidence, confidence_note = _confidence(history_days, forecast.method)

    score = 0  # positive → Wait (prices may rise), negative → Sell

    if slope > 0 and expected >= last:
        reasons.append(
            f"Trend: short-term slope is up ({slope:+.1f} ₹/day); "
            f"7-day outlook {expected:.0f} vs last {last:.0f}."
        )
        score += 1
    elif slope < 0 and expected <= last:
        reasons.append(
            f"Trend: short-term slope is down ({slope:+.1f} ₹/day); "
            f"7-day outlook {expected:.0f} vs last {last:.0f}."
        )
        score -= 1
    else:
        reasons.append(
            f"Trend: mixed (slope {slope:+.1f} ₹/day; MA7 {ma7:.0f}, MA30 {ma30:.0f})."
        )

    season = _seasonality_hint(series)
    reasons.append(str(season["text"]))
    score += int(season["score"])

    arrivals = _arrivals_hint(series)
    reasons.append(str(arrivals["text"]))
    score += int(arrivals["score"])

    rain = _rain_hint(rain_days)
    reasons.append(str(rain["text"]))
    score += int(rain["score"])

    if abs(outlook_change_pct) < 0.015 and abs(score) <= 1:
        signal = "Watch"
    elif score >= 2 or outlook_change_pct >= STRONG_TREND_PCT:
        signal = "Wait"
    elif score <= -2 or outlook_change_pct <= -STRONG_TREND_PCT:
        signal = "Sell"
    else:
        signal = "Watch"

    return TradeSignal(
        signal=signal,
        confidence=confidence,
        confidence_note=confidence_note,
        reasons=reasons,
        forecast=forecast,
        history_days=history_days,
        data_date=data_date,
    )


def evaluate_mae(
    series: list[DailyPrice],
    *,
    holdout_days: int | None = None,
) -> dict[str, float | int | str]:
    """Walk-forward one-step MAE for baseline vs simple model on held-out days."""
    if len(series) < 10:
        raise ValueError("Need at least 10 daily points to evaluate forecasts.")

    n_hold = holdout_days or max(3, int(len(series) * HOLD_FRACTION))
    n_hold = min(n_hold, len(series) - 5)
    start = len(series) - n_hold

    baseline_errors: list[float] = []
    model_errors: list[float] = []
    for index in range(start, len(series)):
        train = series[:index]
        actual = series[index].modal
        base = baseline_forecast(train, horizon=1).days[0].point
        model = moving_average_trend_forecast(train, horizon=1).days[0].point
        # Prefer LightGBM one-step when the train window is long enough.
        boosted = lightgbm_forecast(train, horizon=1)
        if boosted is not None:
            model = boosted.days[0].point
        baseline_errors.append(abs(base - actual))
        model_errors.append(abs(model - actual))

    return {
        "holdout_days": n_hold,
        "baseline_mae": round(_mean(baseline_errors), 4),
        "model_mae": round(_mean(model_errors), 4),
        "improvement_pct": round(
            (1.0 - (_mean(model_errors) / _mean(baseline_errors))) * 100.0,
            2,
        )
        if _mean(baseline_errors) > 0
        else 0.0,
        "winner": "model"
        if _mean(model_errors) < _mean(baseline_errors)
        else "baseline"
        if _mean(model_errors) > _mean(baseline_errors)
        else "tie",
    }


def resolve_rain_for_mandi(db: Session, mandi: str) -> list[ForecastDay] | None:
    row = db.scalars(select(Mandi).where(Mandi.name == mandi).limit(1)).first()
    if row is None or row.latitude is None or row.longitude is None:
        return None
    try:
        return fetch_forecast(float(row.latitude), float(row.longitude))
    except WeatherError:
        return None


def _confidence(history_days: int, method: MethodName) -> tuple[ConfidenceLevel, str]:
    if history_days < LOW_HISTORY_DAYS:
        return (
            "low",
            f"Only {history_days} days of history (< {LOW_HISTORY_DAYS}); confidence is low.",
        )
    if method == "lightgbm" and history_days >= LIGHTGBM_MIN_DAYS:
        return (
            "high",
            f"{history_days} days of history with LightGBM; confidence is higher but not a guarantee.",
        )
    if history_days >= 45:
        return (
            "medium",
            f"{history_days} days of history with moving averages and trend; confidence is medium.",
        )
    return (
        "medium",
        f"{history_days} days of history; confidence is medium.",
    )


def _seasonality_hint(series: list[DailyPrice]) -> dict[str, object]:
    if len(series) < 14:
        return {
            "score": 0,
            "text": "Seasonality: not enough history to judge a seasonal pattern.",
        }
    values = [point.modal for point in series]
    recent = _mean(values[-7:])
    prior = _mean(values[-14:-7])
    if prior <= 0:
        return {"score": 0, "text": "Seasonality: prior week has no usable average."}
    delta = (recent - prior) / prior
    if delta > 0.03:
        return {
            "score": 1,
            "text": f"Seasonality: this week averages {delta * 100:.1f}% above the prior week.",
        }
    if delta < -0.03:
        return {
            "score": -1,
            "text": f"Seasonality: this week averages {abs(delta) * 100:.1f}% below the prior week.",
        }
    return {
        "score": 0,
        "text": "Seasonality: recent weeks are roughly flat versus each other.",
    }


def _arrivals_hint(series: list[DailyPrice]) -> dict[str, object]:
    arrivals = [point.arrival_tonnes for point in series if point.arrival_tonnes is not None]
    if len(arrivals) < 3:
        return {
            "score": 0,
            "text": "Arrivals: no usable arrival volumes in stored rows.",
        }
    recent = _mean(arrivals[-3:])
    prior = _mean(arrivals[-6:-3]) if len(arrivals) >= 6 else _mean(arrivals[:-3] or arrivals)
    if prior <= 0:
        return {
            "score": 0,
            "text": f"Arrivals: recent average {recent:.1f} t (prior window unavailable).",
        }
    delta = (recent - prior) / prior
    # Higher arrivals often pressure prices → lean Sell.
    if delta > 0.15:
        return {
            "score": -1,
            "text": f"Arrivals: recent volumes are up {delta * 100:.0f}% vs the prior window.",
        }
    if delta < -0.15:
        return {
            "score": 1,
            "text": f"Arrivals: recent volumes are down {abs(delta) * 100:.0f}% vs the prior window.",
        }
    return {
        "score": 0,
        "text": f"Arrivals: recent volumes are steady (about {recent:.1f} t).",
    }


def _rain_hint(rain_days: list[ForecastDay] | None) -> dict[str, object]:
    if not rain_days:
        return {
            "score": 0,
            "text": "Rain: weather forecast unavailable for this mandi location.",
        }
    warning = rain_warning_for(rain_days)
    if warning.active:
        return {
            "score": -1,
            "text": "Rain: heavy rain risk in the next 3 days may affect transport and storage.",
        }
    return {
        "score": 0,
        "text": "Rain: no heavy-rain warning in the next 3 days.",
    }


def _feature_rows(series: list[DailyPrice]) -> list[dict[str, float]]:
    values = [point.modal for point in series]
    rows: list[dict[str, float]] = []
    for index in range(30, len(series)):
        window = values[: index + 1]
        target_date = series[index].date
        feats = _features_from_values(window[:-1], target_date)
        rows.append({**feats, "target": values[index]})
    return rows


def _features_from_values(values: list[float], target_date: dt.date) -> list[float]:
    lag1 = values[-1] if values else 0.0
    lag7 = values[-7] if len(values) >= 7 else lag1
    ma7 = _mean(values[-7:]) if values else 0.0
    ma30 = _mean(values[-30:]) if values else 0.0
    trend = _daily_slope(values[-14:]) if len(values) >= 2 else 0.0
    return [
        lag1,
        lag7,
        ma7,
        ma30,
        trend,
        float(target_date.weekday()),
        float(target_date.timetuple().tm_yday),
    ]


def _daily_slope(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    n = len(values)
    xs = list(range(n))
    x_mean = _mean([float(x) for x in xs])
    y_mean = _mean(values)
    denom = sum((x - x_mean) ** 2 for x in xs)
    if denom == 0:
        return 0.0
    numer = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, values, strict=True))
    return numer / denom


def _mean(values: list[float]) -> float:
    if not values:
        return 0.0
    return sum(values) / len(values)


def _std(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = _mean(values)
    return math.sqrt(sum((value - mean) ** 2 for value in values) / (len(values) - 1))


def _as_date(value: object) -> dt.date:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        return dt.date.fromisoformat(value[:10])
    raise RuntimeError("Stored price date could not be read.")
