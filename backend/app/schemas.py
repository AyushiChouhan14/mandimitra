"""API response models for stored mandi prices."""

import datetime as dt
from decimal import Decimal
from typing import Any

from pydantic import BaseModel


class CropListResponse(BaseModel):
    data_date: dt.date
    crops: list[str]


class MandiItem(BaseModel):
    mandi: str
    state: str
    district: str


class MandiListResponse(BaseModel):
    data_date: dt.date
    mandis: list[MandiItem]


class PriceQuote(BaseModel):
    """One stored price. ``date`` is the market date on the row."""

    crop: str
    mandi: str
    state: str
    district: str
    variety: str
    date: dt.date
    min_price: Decimal | None
    max_price: Decimal | None
    modal_price: Decimal | None
    is_sample: bool = False
    # True when ``date`` is more than 3 calendar days before today.
    is_stale: bool = False


class HistoryPoint(BaseModel):
    date: dt.date
    variety: str
    min_price: Decimal | None
    max_price: Decimal | None
    modal_price: Decimal | None
    is_sample: bool = False


class HistoryResponse(BaseModel):
    crop: str
    mandi: str
    data_date: dt.date
    # True when ``data_date`` is more than 3 calendar days before today.
    is_stale: bool = False
    prices: list[HistoryPoint]


class ComparisonItem(BaseModel):
    mandi: str
    variety: str
    date: dt.date
    min_price: Decimal | None
    max_price: Decimal | None
    modal_price: Decimal | None
    arrival_tonnes: Decimal | None = None
    latitude: float | None = None
    longitude: float | None = None
    distance_km: float | None = None
    coord_source: str | None = None
    is_sample: bool = False


class ComparisonResponse(BaseModel):
    crop: str
    district: str
    data_date: dt.date
    origin_mandi: str | None = None
    mandis: list[ComparisonItem]


class WeatherDay(BaseModel):
    date: dt.date
    temp_max: float
    temp_min: float
    rain_probability: int
    rain_mm: float


class WeatherResponse(BaseModel):
    mandi: str | None = None
    latitude: float
    longitude: float
    coord_source: str | None = None
    days: list[WeatherDay]
    rain_warning: bool
    rain_warning_reason_en: str = ""
    rain_warning_reason_hi: str = ""


class ForecastDayRange(BaseModel):
    date: dt.date
    point: float
    low: float
    high: float


class ForecastBlock(BaseModel):
    method: str
    days: list[ForecastDayRange]
    range_low: float
    range_high: float


class SignalReason(BaseModel):
    en: str
    hi: str


class SignalResponse(BaseModel):
    crop: str
    mandi: str
    data_date: dt.date
    is_stale: bool = False
    signal: str
    expected_range_low: float | None = None
    expected_range_high: float | None = None
    confidence: str
    confidence_note: str
    confidence_note_en: str = ""
    confidence_note_hi: str = ""
    reasons: list[SignalReason]
    forecast: ForecastBlock | None = None
    history_days: int
    disclaimer: str = (
        "Informational only — not a guaranteed financial outcome. "
        "Forecasts use stored prices and optional weather; they can be wrong."
    )


class AlertCreate(BaseModel):
    crop: str
    mandi: str
    target_price: float
    direction: str  # "above" | "below"


class AlertItem(BaseModel):
    id: int
    crop: str
    mandi: str
    target_price: Decimal
    direction: str
    status: str  # "active" | "triggered"
    created_at: dt.datetime
    triggered_at: dt.datetime | None = None
    triggered_price: Decimal | None = None
    triggered_price_date: dt.date | None = None


class AlertListResponse(BaseModel):
    active: list[AlertItem]
    triggered: list[AlertItem]


class ChatToolCall(BaseModel):
    name: str
    arguments: dict[str, Any]
    result: dict[str, Any]


class ChatRequest(BaseModel):
    message: str
    # UI language from the frontend ("en" | "hi"). Overrides question language.
    language: str = "en"
    # Deprecated alias; prefer ``language``.
    locale: str | None = None


class ChatResponse(BaseModel):
    answer: str
    tools_used: list[ChatToolCall]
    log_id: int | None = None
    language: str = "en"
    disclaimer: str = (
        "This is guidance based on past data, not a guarantee."
    )
