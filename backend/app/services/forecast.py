"""Price range forecasts and Sell / Wait / Watch signals.

Baseline reference: tomorrow's price = today's last observed modal.
Simple model: 7-day / 30-day moving averages + recent slope → a 7-day RANGE
(low–high), never a single-point claim.

Never invents stored prices. Outputs are informational only.
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Mandi, Price
from app.services.ingest_coverage import partial_dates_for_states
from app.services.prices import is_price_stale
from app.services.weather import ForecastDay, WeatherError, fetch_forecast, rain_warning_for

SignalKind = Literal["Sell", "Wait", "Watch"]
ConfidenceLevel = Literal["low", "medium", "high"]
MethodName = Literal["baseline", "moving_average_trend"]

HORIZON_DAYS = 7
# Fewer than this many real (non-sample) days → Watch only.
MIN_REAL_HISTORY_DAYS = 14
# Percent move vs 30-day average that counts as a clear lean.
TREND_VS_MA30_PCT = 0.03
# Position in the recent 14-day high–low band that counts as "near edge".
RANGE_EDGE_FRAC = 0.15


@dataclass(frozen=True)
class DailyPrice:
    date: dt.date
    modal: float
    arrival_tonnes: float | None = None
    is_sample: bool = False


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
class BilingualReason:
    en: str
    hi: str


@dataclass(frozen=True)
class TradeSignal:
    signal: SignalKind
    confidence: ConfidenceLevel
    confidence_note_en: str
    confidence_note_hi: str
    reasons: list[BilingualReason]
    forecast: PriceForecast | None
    history_days: int
    data_date: dt.date
    is_stale: bool
    expected_range_low: float | None
    expected_range_high: float | None

    @property
    def confidence_note(self) -> str:
        """English note for older callers."""
        return self.confidence_note_en


def load_daily_series(db: Session, crop: str, mandi: str) -> list[DailyPrice]:
    """One modal price per market date (highest modal wins when varieties collide).

    Dates marked ``partial`` for the mandi's state are omitted so an incomplete
    ingest day cannot look like a price drop in forecast/signal.
    """
    rows = db.scalars(
        select(Price)
        .where(Price.commodity == crop, Price.market == mandi)
        .order_by(Price.date.asc(), Price.variety.asc())
    ).all()
    states = {str(row.state) for row in rows if row.state}
    skip_dates = partial_dates_for_states(db, states)
    by_date: dict[dt.date, DailyPrice] = {}
    for row in rows:
        if row.modal_price is None:
            continue
        day = _as_date(row.date)
        if day in skip_dates:
            continue
        modal = float(row.modal_price)
        arrival = float(row.arrival_tonnes) if row.arrival_tonnes is not None else None
        is_sample = bool(getattr(row, "is_sample", False))
        existing = by_date.get(day)
        # Prefer non-sample when both exist; otherwise keep the higher modal.
        if existing is None:
            by_date[day] = DailyPrice(
                date=day, modal=modal, arrival_tonnes=arrival, is_sample=is_sample
            )
            continue
        if existing.is_sample and not is_sample:
            by_date[day] = DailyPrice(
                date=day, modal=modal, arrival_tonnes=arrival, is_sample=is_sample
            )
            continue
        if existing.is_sample == is_sample and modal >= existing.modal:
            by_date[day] = DailyPrice(
                date=day, modal=modal, arrival_tonnes=arrival, is_sample=is_sample
            )
    return [by_date[key] for key in sorted(by_date)]


def real_history(series: list[DailyPrice]) -> list[DailyPrice]:
    """Drop sample / practice rows so signals use real market dates only."""
    return [point for point in series if not point.is_sample]


def baseline_forecast(series: list[DailyPrice], *, horizon: int = HORIZON_DAYS) -> PriceForecast:
    """Reference model: every horizon day equals the last observed price."""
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
    """7-day and 30-day MAs plus recent slope → a 7-day low–high RANGE.

    Returns a range on every day (never a single-number claim). When history is
    too short for both MAs, falls back to the baseline reference centered with
    a small volatility band so the output is still a range.
    """
    if not series:
        raise ValueError("Need at least one observed price.")
    if len(series) < 2:
        last = series[-1]
        band = max(last.modal * 0.02, 1.0)
        days = [
            DayRange(
                date=last.date + dt.timedelta(days=offset),
                point=last.modal,
                low=max(last.modal - band, 0.0),
                high=last.modal + band,
            )
            for offset in range(1, horizon + 1)
        ]
        return PriceForecast(
            method="moving_average_trend",
            days=days,
            range_low=min(day.low for day in days),
            range_high=max(day.high for day in days),
        )

    values = [point.modal for point in series]
    last = series[-1]
    ma7 = _mean(values[-7:])
    ma30 = _mean(values[-30:]) if len(values) >= 7 else _mean(values)
    slope = _daily_slope(values[-min(14, len(values)) :])
    residual = _std([values[i] - values[i - 1] for i in range(1, len(values))])
    # Band width from day-to-day noise and MA spread — keeps output a range.
    band = max(residual * 1.5, abs(ma7 - ma30) * 0.5, last.modal * 0.02, 1.0)

    # Blend last price toward the MAs, then walk the short-term slope forward.
    anchor = 0.5 * last.modal + 0.3 * ma7 + 0.2 * ma30
    days: list[DayRange] = []
    for offset in range(1, horizon + 1):
        point = max(anchor + slope * offset, 0.0)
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


def forecast_price_range(series: list[DailyPrice], *, horizon: int = HORIZON_DAYS) -> PriceForecast:
    """Simple model used by /signal (MA + trend range). Baseline stays for eval."""
    return moving_average_trend_forecast(series, horizon=horizon)


def build_signal(
    series: list[DailyPrice],
    *,
    rain_days: list[ForecastDay] | None = None,
    horizon: int = HORIZON_DAYS,
    today: dt.date | None = None,
) -> TradeSignal:
    """Sell / Wait / Watch from real history, range forecast, and optional rain.

    Hard rules (never Sell/Wait when these fire):
    - only sample rows exist
    - latest real price is stale (>3 days old)
    - fewer than 14 real history days
    """
    if not series:
        raise ValueError("Need stored prices to build a signal.")

    real = real_history(series)
    sample_only = not real and any(point.is_sample for point in series)

    if sample_only:
        data_date = series[-1].date
        return _watch_only(
            data_date=data_date,
            history_days=0,
            is_stale=is_price_stale(data_date, today=today),
            reason=BilingualReason(
                en="Only sample / practice prices are stored — not enough real market data for Sell or Wait.",
                hi="केवल नमूना / अभ्यास भाव उपलब्ध हैं — बेचें या रुकें के लिए असली मंडी डेटा पर्याप्त नहीं।",
            ),
            note_en="Confidence is low because only sample data is available.",
            note_hi="केवल नमूना डेटा होने से भरोसा कम है।",
        )

    if not real:
        raise ValueError("Need stored prices to build a signal.")

    data_date = real[-1].date
    history_days = len(real)
    stale = is_price_stale(data_date, today=today)

    # Stale latest price → Watch only.
    if stale:
        age = ((today or dt.date.today()) - data_date).days
        return _watch_only(
            data_date=data_date,
            history_days=history_days,
            is_stale=True,
            reason=BilingualReason(
                en=(
                    f"Latest price is {age} days old (market date {data_date.isoformat()}) "
                    "and may not match today's market. Check with your local mandi."
                ),
                hi=(
                    f"नवीनतम भाव {age} दिन पुराना है (मंडी तिथि {data_date.isoformat()}) "
                    "और आज के बाज़ार से मेल नहीं खा सकता। अपनी स्थानीय मंडी से जाँच करें।"
                ),
            ),
            note_en="Confidence is low because the latest price is stale.",
            note_hi="नवीनतम भाव पुराना होने से भरोसा कम है।",
        )

    # Short real history → Watch only.
    if history_days < MIN_REAL_HISTORY_DAYS:
        return _watch_only(
            data_date=data_date,
            history_days=history_days,
            is_stale=False,
            reason=BilingualReason(
                en=(
                    f"Only {history_days} days of real price history "
                    f"(need at least {MIN_REAL_HISTORY_DAYS}). Still collecting data."
                ),
                hi=(
                    f"असली भाव का इतिहास केवल {history_days} दिन का है "
                    f"(कम से कम {MIN_REAL_HISTORY_DAYS} दिन चाहिए)। डेटा अभी इकट्ठा हो रहा है।"
                ),
            ),
            note_en=(
                f"Confidence is low with only {history_days} days of real history "
                f"(<{MIN_REAL_HISTORY_DAYS})."
            ),
            note_hi=(
                f"केवल {history_days} दिन के असली इतिहास से भरोसा कम है "
                f"(<{MIN_REAL_HISTORY_DAYS})।"
            ),
        )

    # Enough fresh real history — build a 7-day range and a simple score.
    forecast = forecast_price_range(real, horizon=horizon)
    values = [point.modal for point in real]
    last = values[-1]
    ma30 = _mean(values[-min(30, len(values)) :])
    slope = _daily_slope(values[-min(14, len(values)) :])
    recent = values[-min(14, len(values)) :]
    recent_low = min(recent)
    recent_high = max(recent)
    span = max(recent_high - recent_low, 1.0)
    # 0 = at recent low, 1 = at recent high.
    range_pos = (last - recent_low) / span

    reasons: list[BilingualReason] = []
    # Positive score → Wait (prices may firm); negative → Sell.
    score = 0
    # True when MA+slope already gives a clear lean — range/rain then explain
    # but must not cancel Sell/Wait (a rising series always ends near its high).
    strong_trend = False

    # 1) Latest price vs 30-day average + recent slope.
    vs_ma = ((last - ma30) / ma30) if ma30 else 0.0
    if vs_ma >= TREND_VS_MA30_PCT and slope > 0:
        score += 2
        strong_trend = True
        reasons.append(
            BilingualReason(
                en=(
                    f"Price is {vs_ma * 100:.1f}% above the 30-day average "
                    f"with an upward recent trend ({slope:+.1f} ₹/day)."
                ),
                hi=(
                    f"भाव 30 दिन के औसत से {vs_ma * 100:.1f}% ऊपर है "
                    f"और हाल का रुझान ऊपर है ({slope:+.1f} ₹/दिन)।"
                ),
            )
        )
    elif vs_ma <= -TREND_VS_MA30_PCT and slope < 0:
        score -= 2
        strong_trend = True
        reasons.append(
            BilingualReason(
                en=(
                    f"Price is {abs(vs_ma) * 100:.1f}% below the 30-day average "
                    f"with a downward recent trend ({slope:+.1f} ₹/day)."
                ),
                hi=(
                    f"भाव 30 दिन के औसत से {abs(vs_ma) * 100:.1f}% नीचे है "
                    f"और हाल का रुझान नीचे है ({slope:+.1f} ₹/दिन)।"
                ),
            )
        )
    else:
        reasons.append(
            BilingualReason(
                en=(
                    f"Price is close to the 30-day average "
                    f"({vs_ma * 100:+.1f}%; slope {slope:+.1f} ₹/day)."
                ),
                hi=(
                    f"भाव 30 दिन के औसत के पास है "
                    f"({vs_ma * 100:+.1f}%; ढलान {slope:+.1f} ₹/दिन)।"
                ),
            )
        )

    # 2) Where the latest price sits in the recent 14-day high–low band.
    # Only tips the score when the MA trend is mixed.
    if range_pos >= 1.0 - RANGE_EDGE_FRAC:
        if not strong_trend:
            score -= 1
        reasons.append(
            BilingualReason(
                en="Latest price is near the top of the recent 14-day range.",
                hi="नवीनतम भाव हाल के 14 दिन की ऊपरी सीमा के पास है।",
            )
        )
    elif range_pos <= RANGE_EDGE_FRAC:
        if not strong_trend:
            score += 1
        reasons.append(
            BilingualReason(
                en="Latest price is near the bottom of the recent 14-day range.",
                hi="नवीनतम भाव हाल के 14 दिन की निचली सीमा के पास है।",
            )
        )
    else:
        reasons.append(
            BilingualReason(
                en="Latest price sits in the middle of the recent 14-day range.",
                hi="नवीनतम भाव हाल के 14 दिन की सीमा के बीच में है।",
            )
        )

    # 3) Optional rain lean (heavy rain → storage/transport risk → Sell lean).
    # Informational always; score only when trend is mixed so rain can tip Watch.
    rain = _rain_hint(rain_days)
    reasons.append(rain["reason"])
    if not strong_trend:
        score += int(rain["score"])

    if score >= 2:
        signal: SignalKind = "Wait"
    elif score <= -2:
        signal = "Sell"
    else:
        signal = "Watch"

    confidence, note_en, note_hi = _confidence(history_days)

    return TradeSignal(
        signal=signal,
        confidence=confidence,
        confidence_note_en=note_en,
        confidence_note_hi=note_hi,
        reasons=reasons,
        forecast=forecast,
        history_days=history_days,
        data_date=data_date,
        is_stale=False,
        expected_range_low=forecast.range_low,
        expected_range_high=forecast.range_high,
    )


def evaluate_mae(
    series: list[DailyPrice],
    *,
    holdout_days: int | None = None,
) -> dict[str, float | int | str]:
    """Walk-forward one-step MAE: baseline (tomorrow=today) vs MA+trend model.

    Raises ValueError when there is too little history to evaluate honestly.
    """
    real = real_history(series) or series
    if len(real) < 10:
        raise ValueError(
            f"Need at least 10 daily points to evaluate forecasts "
            f"(have {len(real)}). Not enough history for a fair MAE comparison."
        )

    n_hold = holdout_days or max(3, int(len(real) * 0.2))
    n_hold = min(n_hold, len(real) - 5)
    if n_hold < 3:
        raise ValueError(
            f"Need a larger hold-out window (have {len(real)} days). "
            "Not enough history for a fair MAE comparison."
        )
    start = len(real) - n_hold

    baseline_errors: list[float] = []
    model_errors: list[float] = []
    for index in range(start, len(real)):
        train = real[:index]
        actual = real[index].modal
        base = baseline_forecast(train, horizon=1).days[0].point
        # Compare mid-point of the model range to the actual (range is the claim;
        # MAE still needs a scalar).
        model_day = moving_average_trend_forecast(train, horizon=1).days[0]
        model = (model_day.low + model_day.high) / 2.0
        baseline_errors.append(abs(base - actual))
        model_errors.append(abs(model - actual))

    base_mae = _mean(baseline_errors)
    model_mae = _mean(model_errors)
    return {
        "holdout_days": n_hold,
        "baseline_mae": round(base_mae, 4),
        "model_mae": round(model_mae, 4),
        "improvement_pct": round((1.0 - (model_mae / base_mae)) * 100.0, 2)
        if base_mae > 0
        else 0.0,
        "winner": "model"
        if model_mae < base_mae
        else "baseline"
        if model_mae > base_mae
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


def _watch_only(
    *,
    data_date: dt.date,
    history_days: int,
    is_stale: bool,
    reason: BilingualReason,
    note_en: str,
    note_hi: str,
) -> TradeSignal:
    return TradeSignal(
        signal="Watch",
        confidence="low",
        confidence_note_en=note_en,
        confidence_note_hi=note_hi,
        reasons=[reason],
        forecast=None,
        history_days=history_days,
        data_date=data_date,
        is_stale=is_stale,
        expected_range_low=None,
        expected_range_high=None,
    )


def _confidence(history_days: int) -> tuple[ConfidenceLevel, str, str]:
    if history_days >= 45:
        return (
            "medium",
            f"{history_days} days of real history; confidence is medium (not a guarantee).",
            f"{history_days} दिन का असली इतिहास; भरोसा मध्यम है (गारंटी नहीं)।",
        )
    return (
        "low",
        f"{history_days} days of real history; confidence is still low.",
        f"{history_days} दिन का असली इतिहास; भरोसा अभी भी कम है।",
    )


def _rain_hint(rain_days: list[ForecastDay] | None) -> dict[str, object]:
    if not rain_days:
        return {
            "score": 0,
            "reason": BilingualReason(
                en="Rain forecast unavailable for this mandi location.",
                hi="इस मंडी के लिए वर्षा पूर्वानुमान उपलब्ध नहीं।",
            ),
        }
    warning = rain_warning_for(rain_days)
    if warning.active:
        return {
            "score": -1,
            "reason": BilingualReason(
                en="Heavy rain risk in the next 3 days may affect transport and storage.",
                hi="अगले 3 दिनों में भारी बारिश का खतरा — ढुलाई और भंडारण प्रभावित हो सकते हैं।",
            ),
        }
    return {
        "score": 0,
        "reason": BilingualReason(
            en="No heavy-rain warning in the next 3 days.",
            hi="अगले 3 दिनों में भारी बारिश की चेतावनी नहीं।",
        ),
    }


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
