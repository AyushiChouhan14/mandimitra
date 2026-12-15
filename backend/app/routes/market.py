"""Read-only crop, mandi, price, and weather routes."""

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Mandi
from app.schemas import (
    ComparisonResponse,
    CropListResponse,
    ForecastBlock,
    ForecastDayRange,
    HistoryResponse,
    MandiListResponse,
    PriceQuote,
    SignalReason,
    SignalResponse,
    WeatherDay,
    WeatherResponse,
)
from app.services.forecast import build_signal, load_daily_series, resolve_rain_for_mandi
from app.services.prices import compare_district, latest_price, list_crops, list_mandis, price_history
from app.services.weather import WeatherError, fetch_forecast, rain_warning_for

router = APIRouter(tags=["prices"])


@router.get("/crops", response_model=CropListResponse)
def get_crops(db: Session = Depends(get_db)) -> CropListResponse:
    """Return distinct crop names stored on price records."""
    result = list_crops(db)
    if result is None:
        raise HTTPException(status_code=404, detail="No crops are available.")
    return result


@router.get("/mandis", response_model=MandiListResponse)
def get_mandis(
    state: str | None = Query(default=None, description="Optional state filter."),
    db: Session = Depends(get_db),
) -> MandiListResponse:
    """Return distinct mandis from stored prices. ``mandi`` is the market name."""
    selected = _optional_text(state)
    result = list_mandis(db, selected)
    if result is None:
        if selected:
            raise HTTPException(status_code=404, detail=f"No mandis found for state '{selected}'.")
        raise HTTPException(status_code=404, detail="No mandis are available.")
    return result


@router.get("/prices/latest", response_model=PriceQuote)
def get_latest_price(
    crop: str = Query(..., min_length=1, description="Crop name. Matches the stored commodity."),
    mandi: str = Query(..., min_length=1, description="Mandi name. Matches the stored market."),
    db: Session = Depends(get_db),
) -> PriceQuote:
    """Return the newest stored price for a crop and mandi."""
    selected_crop = _required_text(crop, "crop")
    selected_mandi = _required_text(mandi, "mandi")
    result = latest_price(db, selected_crop, selected_mandi)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"No price found for {selected_crop} at {selected_mandi}.",
        )
    return result


@router.get("/prices/history", response_model=HistoryResponse)
def get_price_history(
    crop: str = Query(..., min_length=1),
    mandi: str = Query(..., min_length=1),
    days: int = Query(30, ge=1, description="Calendar days ending on the latest stored market date."),
    db: Session = Depends(get_db),
) -> HistoryResponse:
    """Return stored prices ordered by market date, oldest first."""
    selected_crop = _required_text(crop, "crop")
    selected_mandi = _required_text(mandi, "mandi")
    result = price_history(db, selected_crop, selected_mandi, days)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"No historical prices found for {selected_crop} at {selected_mandi}.",
        )
    return result


@router.get("/compare", response_model=ComparisonResponse)
def get_comparison(
    crop: str = Query(..., min_length=1),
    district: str = Query(..., min_length=1),
    origin_mandi: str | None = Query(
        default=None,
        description="Home mandi name. Distance uses haversine from this mandi's coordinates.",
    ),
    db: Session = Depends(get_db),
) -> ComparisonResponse:
    """Compare the latest stored price for each mandi in a district."""
    selected_crop = _required_text(crop, "crop")
    selected_district = _required_text(district, "district")
    home = _optional_text(origin_mandi)
    result = compare_district(
        db,
        selected_crop,
        selected_district,
        origin_mandi=home,
    )
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"No comparison prices found for {selected_crop} in {selected_district}.",
        )
    return result


@router.get("/signal", response_model=SignalResponse, tags=["forecast"])
def get_signal(
    crop: str = Query(..., min_length=1, description="Crop name. Matches the stored commodity."),
    mandi: str = Query(..., min_length=1, description="Mandi name. Matches the stored market."),
    db: Session = Depends(get_db),
) -> SignalResponse:
    """Sell / Wait / Watch from real stored prices, MA+trend range, and rain."""
    selected_crop = _required_text(crop, "crop")
    selected_mandi = _required_text(mandi, "mandi")
    series = load_daily_series(db, selected_crop, selected_mandi)
    if not series:
        raise HTTPException(
            status_code=404,
            detail=f"No stored prices for {selected_crop} at {selected_mandi}.",
        )
    rain_days = resolve_rain_for_mandi(db, selected_mandi)
    result = build_signal(series, rain_days=rain_days)
    forecast_block: ForecastBlock | None = None
    if result.forecast is not None:
        forecast_block = ForecastBlock(
            method=result.forecast.method,
            range_low=result.forecast.range_low,
            range_high=result.forecast.range_high,
            days=[
                ForecastDayRange(
                    date=day.date,
                    point=day.point,
                    low=day.low,
                    high=day.high,
                )
                for day in result.forecast.days
            ],
        )
    return SignalResponse(
        crop=selected_crop,
        mandi=selected_mandi,
        data_date=result.data_date,
        is_stale=result.is_stale,
        signal=result.signal,
        expected_range_low=result.expected_range_low,
        expected_range_high=result.expected_range_high,
        confidence=result.confidence,
        confidence_note=result.confidence_note_en,
        confidence_note_en=result.confidence_note_en,
        confidence_note_hi=result.confidence_note_hi,
        reasons=[SignalReason(en=item.en, hi=item.hi) for item in result.reasons],
        history_days=result.history_days,
        forecast=forecast_block,
    )


@router.get("/weather", response_model=WeatherResponse, tags=["weather"])
def get_weather(
    mandi: str | None = Query(default=None, description="Mandi name from the mandis table."),
    lat: float | None = Query(default=None, description="Latitude override."),
    lon: float | None = Query(default=None, description="Longitude override."),
    db: Session = Depends(get_db),
) -> WeatherResponse:
    """Return a 7-day Open-Meteo forecast for a mandi or explicit coordinates."""
    selected_mandi = _optional_text(mandi)
    latitude: float | None = lat
    longitude: float | None = lon
    coord_source: str | None = None
    mandi_name: str | None = selected_mandi

    if latitude is None or longitude is None:
        if not selected_mandi:
            raise HTTPException(
                status_code=422,
                detail="Provide mandi= or both lat= and lon=.",
            )
        row = db.scalars(select(Mandi).where(Mandi.name == selected_mandi).limit(1)).first()
        if row is None or row.latitude is None or row.longitude is None:
            raise HTTPException(
                status_code=404,
                detail="location unavailable for this mandi",
            )
        latitude = float(row.latitude)
        longitude = float(row.longitude)
        coord_source = _normalize_coord_source(row.coord_source)
        mandi_name = row.name
    elif selected_mandi:
        row = db.scalars(select(Mandi).where(Mandi.name == selected_mandi).limit(1)).first()
        if row is not None:
            coord_source = _normalize_coord_source(row.coord_source)
            mandi_name = row.name

    try:
        forecast = fetch_forecast(latitude, longitude)
    except WeatherError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    warning = rain_warning_for(forecast)
    return WeatherResponse(
        mandi=mandi_name,
        latitude=latitude,
        longitude=longitude,
        coord_source=coord_source,
        days=[
            WeatherDay(
                date=dt.date.fromisoformat(day.date),
                temp_max=day.temp_max,
                temp_min=day.temp_min,
                rain_probability=day.rain_probability,
                rain_mm=day.rain_mm,
            )
            for day in forecast
        ],
        rain_warning=warning.active,
        rain_warning_reason_en=warning.reason_en,
        rain_warning_reason_hi=warning.reason_hi,
    )


def _required_text(value: str, label: str) -> str:
    text = value.strip()
    if not text:
        raise HTTPException(status_code=422, detail=f"{label} must not be empty.")
    return text


def _optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return text or None


def _normalize_coord_source(value: str | None) -> str | None:
    if value is None:
        return None
    raw = value.strip().casefold()
    if raw in {"exact", "market", "manual"}:
        return "exact"
    if raw in {"district_centre", "district_fallback", "district_center"}:
        return "district_centre"
    return value
