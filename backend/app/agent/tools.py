"""Agent tools that wrap stored prices, weather, and signal services."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.provider import ToolSpec
from app.models import Mandi, Price
from app.services.forecast import build_signal, load_daily_series, resolve_rain_for_mandi
from app.services.prices import compare_district, latest_price, price_history
from app.services.weather import WeatherError, fetch_forecast, rain_warning_for

STALE_AFTER_DAYS = 3

CROP_ALIASES = {
    "soybean": "soyabean",
    "soya": "soyabean",
    "soyabean": "soyabean",
    "wheat": "wheat",
    "gehu": "wheat",
    "gehun": "wheat",
    "onion": "onion",
    "pyaz": "onion",
    "potato": "potato",
    "aloo": "potato",
}

TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        name="get_price",
        description="Latest stored modal price for a crop at a mandi. Never invents prices.",
        parameters={
            "type": "object",
            "properties": {
                "crop": {
                    "type": "string",
                    "description": "Crop / commodity name, e.g. Soyabean or Wheat.",
                },
                "mandi": {
                    "type": "string",
                    "description": "Mandi / market name, e.g. Bhopal or Indore APMC.",
                },
            },
            "required": ["crop", "mandi"],
        },
    ),
    ToolSpec(
        name="get_trend",
        description="Recent price trend from stored history for a crop and mandi.",
        parameters={
            "type": "object",
            "properties": {
                "crop": {"type": "string"},
                "mandi": {"type": "string"},
                "days": {
                    "type": "integer",
                    "description": "History window ending on the latest stored date. Default 30.",
                    "minimum": 2,
                    "maximum": 90,
                },
            },
            "required": ["crop", "mandi"],
        },
    ),
    ToolSpec(
        name="compare_mandis",
        description="Compare latest stored prices for a crop across mandis in one district.",
        parameters={
            "type": "object",
            "properties": {
                "crop": {"type": "string"},
                "district": {
                    "type": "string",
                    "description": "District name, e.g. Indore or Bhopal.",
                },
                "origin_mandi": {
                    "type": "string",
                    "description": "Optional home mandi for distance context.",
                },
            },
            "required": ["crop", "district"],
        },
    ),
    ToolSpec(
        name="get_weather",
        description="7-day Open-Meteo weather for a mandi that has stored coordinates.",
        parameters={
            "type": "object",
            "properties": {
                "mandi": {"type": "string", "description": "Mandi name from the mandis table."},
            },
            "required": ["mandi"],
        },
    ),
    ToolSpec(
        name="get_signal",
        description=(
            "Sell / Wait / Watch advice from stored prices. Informational only — not a guarantee."
        ),
        parameters={
            "type": "object",
            "properties": {
                "crop": {"type": "string"},
                "mandi": {"type": "string"},
            },
            "required": ["crop", "mandi"],
        },
    ),
]


ToolHandler = Callable[..., dict[str, Any]]


def build_tool_handlers(db: Session) -> dict[str, ToolHandler]:
    return {
        "get_price": lambda **kwargs: tool_get_price(db, **kwargs),
        "get_trend": lambda **kwargs: tool_get_trend(db, **kwargs),
        "compare_mandis": lambda **kwargs: tool_compare_mandis(db, **kwargs),
        "get_weather": lambda **kwargs: tool_get_weather(db, **kwargs),
        "get_signal": lambda **kwargs: tool_get_signal(db, **kwargs),
    }


def execute_tool(db: Session, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    handlers = build_tool_handlers(db)
    handler = handlers.get(name)
    if handler is None:
        return {"ok": False, "error": f"Unknown tool: {name}"}
    try:
        return handler(**_filter_args(arguments))
    except TypeError as exc:
        return {"ok": False, "error": f"Bad arguments for {name}: {exc}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def tool_result_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, default=_json_default, ensure_ascii=False)


def tool_get_price(db: Session, *, crop: str, mandi: str) -> dict[str, Any]:
    resolved_crop = resolve_crop(db, crop)
    resolved_mandi = resolve_mandi(db, mandi)
    if resolved_crop is None:
        return {
            "ok": False,
            "missing": True,
            "error": f"No stored crop matching '{crop}'.",
        }
    if resolved_mandi is None:
        return {
            "ok": False,
            "missing": True,
            "error": f"No stored mandi matching '{mandi}'.",
        }
    quote = latest_price(db, resolved_crop, resolved_mandi)
    if quote is None:
        return {
            "ok": False,
            "missing": True,
            "crop": resolved_crop,
            "mandi": resolved_mandi,
            "error": "No stored price for this crop and mandi.",
        }
    market_date = quote.date
    return {
        "ok": True,
        "crop": quote.crop,
        "mandi": quote.mandi,
        "district": quote.district,
        "state": quote.state,
        "variety": quote.variety,
        "market_date": market_date.isoformat(),
        "modal_price": _num(quote.modal_price),
        "min_price": _num(quote.min_price),
        "max_price": _num(quote.max_price),
        "unit": "INR per quintal",
        "stale": _is_stale(market_date),
        "stale_note": _stale_note(market_date),
    }


def tool_get_trend(
    db: Session,
    *,
    crop: str,
    mandi: str,
    days: int = 30,
) -> dict[str, Any]:
    resolved_crop = resolve_crop(db, crop)
    resolved_mandi = resolve_mandi(db, mandi)
    if resolved_crop is None:
        return {"ok": False, "missing": True, "error": f"No stored crop matching '{crop}'."}
    if resolved_mandi is None:
        return {"ok": False, "missing": True, "error": f"No stored mandi matching '{mandi}'."}

    window = max(2, min(int(days or 30), 90))
    history = price_history(db, resolved_crop, resolved_mandi, window)
    if history is None or not history.prices:
        return {
            "ok": False,
            "missing": True,
            "crop": resolved_crop,
            "mandi": resolved_mandi,
            "error": "No stored history for this crop and mandi.",
        }

    by_date: dict[dt.date, float] = {}
    for point in history.prices:
        modal = _num(point.modal_price)
        if modal is None:
            continue
        by_date[point.date] = modal
    ordered = sorted(by_date.items())
    if len(ordered) < 2:
        return {
            "ok": False,
            "missing": True,
            "crop": resolved_crop,
            "mandi": resolved_mandi,
            "error": "Not enough history points to show a trend.",
            "history_days": len(ordered),
        }

    first_date, first_price = ordered[0]
    last_date, last_price = ordered[-1]
    change = last_price - first_price
    change_pct = (change / first_price * 100.0) if first_price else 0.0
    return {
        "ok": True,
        "crop": resolved_crop,
        "mandi": resolved_mandi,
        "data_date": history.data_date.isoformat(),
        "window_days": window,
        "points": len(ordered),
        "first_date": first_date.isoformat(),
        "first_modal": first_price,
        "last_date": last_date.isoformat(),
        "last_modal": last_price,
        "change_rupees": round(change, 2),
        "change_pct": round(change_pct, 2),
        "unit": "INR per quintal",
        "stale": _is_stale(history.data_date),
        "stale_note": _stale_note(history.data_date),
    }


def tool_compare_mandis(
    db: Session,
    *,
    crop: str,
    district: str,
    origin_mandi: str | None = None,
) -> dict[str, Any]:
    resolved_crop = resolve_crop(db, crop)
    resolved_district = resolve_district(db, district)
    if resolved_crop is None:
        return {"ok": False, "missing": True, "error": f"No stored crop matching '{crop}'."}
    if resolved_district is None:
        return {
            "ok": False,
            "missing": True,
            "error": f"No stored district matching '{district}'.",
        }

    home = None
    if origin_mandi:
        home = resolve_mandi(db, origin_mandi)

    result = compare_district(
        db,
        resolved_crop,
        resolved_district,
        origin_mandi=home,
    )
    if result is None or not result.mandis:
        return {
            "ok": False,
            "missing": True,
            "crop": resolved_crop,
            "district": resolved_district,
            "error": "No comparison prices found for this crop and district.",
        }

    rows = [
        {
            "mandi": item.mandi,
            "market_date": item.date.isoformat(),
            "modal_price": _num(item.modal_price),
            "arrival_tonnes": _num(item.arrival_tonnes),
            "distance_km": item.distance_km,
            "stale": _is_stale(item.date),
        }
        for item in result.mandis
    ]
    return {
        "ok": True,
        "crop": result.crop,
        "district": result.district,
        "data_date": result.data_date.isoformat(),
        "origin_mandi": result.origin_mandi,
        "mandis": rows,
        "unit": "INR per quintal",
        "stale": _is_stale(result.data_date),
        "stale_note": _stale_note(result.data_date),
    }


def tool_get_weather(db: Session, *, mandi: str) -> dict[str, Any]:
    resolved = resolve_mandi_row(db, mandi)
    if resolved is None:
        return {
            "ok": False,
            "missing": True,
            "error": f"No stored mandi matching '{mandi}'.",
        }
    if resolved.latitude is None or resolved.longitude is None:
        return {
            "ok": False,
            "missing": True,
            "mandi": resolved.name,
            "error": "location unavailable for this mandi",
        }
    try:
        days = fetch_forecast(float(resolved.latitude), float(resolved.longitude))
    except WeatherError as exc:
        return {"ok": False, "error": str(exc), "mandi": resolved.name}

    warning = rain_warning_for(days)
    return {
        "ok": True,
        "mandi": resolved.name,
        "latitude": float(resolved.latitude),
        "longitude": float(resolved.longitude),
        "coord_source": resolved.coord_source,
        "days": [
            {
                "date": day.date,
                "temp_max": day.temp_max,
                "temp_min": day.temp_min,
                "rain_probability": day.rain_probability,
                "rain_mm": day.rain_mm,
            }
            for day in days
        ],
        "rain_warning": warning.active,
        "rain_warning_reason_en": warning.reason_en,
        "rain_warning_reason_hi": warning.reason_hi,
    }


def tool_get_signal(db: Session, *, crop: str, mandi: str) -> dict[str, Any]:
    resolved_crop = resolve_crop(db, crop)
    resolved_mandi = resolve_mandi(db, mandi)
    if resolved_crop is None:
        return {"ok": False, "missing": True, "error": f"No stored crop matching '{crop}'."}
    if resolved_mandi is None:
        return {"ok": False, "missing": True, "error": f"No stored mandi matching '{mandi}'."}

    series = load_daily_series(db, resolved_crop, resolved_mandi)
    if not series:
        return {
            "ok": False,
            "missing": True,
            "crop": resolved_crop,
            "mandi": resolved_mandi,
            "error": "No stored prices for a sell / wait signal.",
        }

    rain = resolve_rain_for_mandi(db, resolved_mandi)
    result = build_signal(series, rain_days=rain)
    forecast = None
    if result.forecast is not None:
        forecast = {
            "method": result.forecast.method,
            "range_low": result.forecast.range_low,
            "range_high": result.forecast.range_high,
        }
    return {
        "ok": True,
        "crop": resolved_crop,
        "mandi": resolved_mandi,
        "data_date": result.data_date.isoformat(),
        "signal": result.signal,
        "confidence": result.confidence,
        "confidence_note": result.confidence_note,
        "reasons": result.reasons[:5],
        "forecast": forecast,
        "history_days": result.history_days,
        "disclaimer": (
            "Informational only — not a guaranteed financial outcome. "
            "Guidance based on past data."
        ),
        "stale": _is_stale(result.data_date),
        "stale_note": _stale_note(result.data_date),
    }


def resolve_crop(db: Session, name: str) -> str | None:
    needle = name.strip()
    if not needle:
        return None
    crops = list(db.scalars(select(Price.commodity).distinct()).all())
    return _best_match(needle, crops, aliases=CROP_ALIASES)


def resolve_mandi(db: Session, name: str) -> str | None:
    row = resolve_mandi_row(db, name)
    return row.name if row else None


def resolve_mandi_row(db: Session, name: str) -> Mandi | None:
    needle = name.strip()
    if not needle:
        return None
    # Prefer mandis table, then markets seen on prices.
    mandi_names = list(db.scalars(select(Mandi.name).distinct()).all())
    market_names = list(db.scalars(select(Price.market).distinct()).all())
    matched = _best_match(needle, mandi_names) or _best_match(needle, market_names)
    if matched is None:
        return None
    row = db.scalars(select(Mandi).where(Mandi.name == matched).limit(1)).first()
    if row is not None:
        return row
    # Synthetic row when only prices know the market name.
    price_row = db.scalars(select(Price).where(Price.market == matched).limit(1)).first()
    if price_row is None:
        return None
    return Mandi(
        name=matched,
        state=price_row.state,
        district=price_row.district,
        latitude=None,
        longitude=None,
        coord_source=None,
        coord_checked=False,
    )


def resolve_district(db: Session, name: str) -> str | None:
    needle = name.strip()
    if not needle:
        return None
    districts = list(db.scalars(select(Price.district).distinct()).all())
    return _best_match(needle, districts)


def _best_match(
    needle: str,
    options: list[str],
    *,
    aliases: dict[str, str] | None = None,
) -> str | None:
    if not options:
        return None
    folded = needle.casefold().strip()
    alias_target = None
    if aliases:
        alias_target = aliases.get(folded)
        for key, value in aliases.items():
            if key in folded or folded in key:
                alias_target = value
                break

    exact = [opt for opt in options if opt.casefold() == folded]
    if exact:
        return exact[0]

    if alias_target:
        aliased = [opt for opt in options if alias_target in opt.casefold()]
        if len(aliased) == 1:
            return aliased[0]
        if aliased:
            return sorted(aliased, key=len)[0]

    contains = [
        opt
        for opt in options
        if folded in opt.casefold() or opt.casefold() in folded
    ]
    if len(contains) == 1:
        return contains[0]
    if contains:
        # Prefer the shortest name that still contains the query.
        return sorted(contains, key=lambda item: (len(item), item))[0]
    return None


def _is_stale(market_date: dt.date) -> bool:
    today = dt.date.today()
    return (today - market_date).days > STALE_AFTER_DAYS


def _stale_note(market_date: dt.date) -> str | None:
    if not _is_stale(market_date):
        return None
    age = (dt.date.today() - market_date).days
    return f"Data is {age} days old (market date {market_date.isoformat()})."


def _num(value: Decimal | float | int | None) -> float | None:
    if value is None:
        return None
    return float(value)


def _json_default(value: Any) -> Any:
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(f"Cannot JSON-encode {type(value)!r}")


def _filter_args(arguments: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in arguments.items() if value is not None}
