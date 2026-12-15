"""Agent tools that wrap stored prices, weather, and signal services."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.provider import ToolSpec
from app.config import get_settings
from app.models import Mandi, Price
from app.services.forecast import build_signal, load_daily_series, resolve_rain_for_mandi
from app.services.prices import (
    compare_district,
    is_price_stale,
    latest_price,
    price_history,
)
from app.services.weather import WeatherError, fetch_forecast, rain_warning_for

_HI_MONTHS = (
    "",
    "जनवरी",
    "फ़रवरी",
    "मार्च",
    "अप्रैल",
    "मई",
    "जून",
    "जुलाई",
    "अगस्त",
    "सितंबर",
    "अक्टूबर",
    "नवंबर",
    "दिसंबर",
)
_EN_MONTHS_SHORT = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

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

# Hindi display names for bilingual labels in every UI language.
CROP_HI = {
    "soyabean": "सोयाबीन",
    "soybean": "सोयाबीन",
    "wheat": "गेहूँ",
    "paddy": "धान",
    "rice": "चावल",
    "onion": "प्याज",
    "potato": "आलू",
    "tomato": "टमाटर",
    "cotton": "कपास",
    "maize": "मक्का",
    "gram": "चना",
    "mustard": "सरसों",
    "groundnut": "मूंगफली",
    "garlic": "लहसुन",
    "masur": "मसूर",
    "masur dal": "मसूर दाल",
}

MANDI_HI = {
    "bhopal": "भोपाल",
    "bhopal apmc": "भोपाल",
    "indore": "इंदौर",
    "indore apmc": "इंदौर",
    "sanwer apmc": "सांवेर",
    "ujjain": "उज्जैन",
    "ujjain apmc": "उज्जैन",
}

TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        name="get_price",
        description=(
            "Latest stored modal price (आम भाव = most common traded price of the day) "
            "for a crop and mandi. Includes is_sample and natural date labels. Never invents prices."
        ),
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
            "Sell / Wait / Watch guidance for a crop and mandi. "
            "ALWAYS call this when the farmer asks whether to sell or wait. "
            "Uses the same logic as GET /signal: real (non-sample) history, "
            "stale/short-history → Watch only, expected 7-day price RANGE, "
            "confidence, and bilingual reasons. Informational only — never a guaranteed price."
        ),
        parameters={
            "type": "object",
            "properties": {
                "crop": {
                    "type": "string",
                    "description": "Crop / commodity name, e.g. Soyabean or Wheat.",
                },
                "mandi": {
                    "type": "string",
                    "description": "Mandi / market name, e.g. Bhopal.",
                },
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
    day = _market_day_phrases(market_date)
    is_sample = bool(quote.is_sample) or get_settings().sample_mode
    return {
        "ok": True,
        "crop": quote.crop,
        "mandi": quote.mandi,
        **_name_fields(crop=quote.crop, mandi=quote.mandi),
        "district": quote.district,
        "state": quote.state,
        "variety": quote.variety,
        "market_date": market_date.isoformat(),
        "price_day_en": day["en"],
        "price_day_hi": day["hi"],
        "is_today": day["is_today"],
        "modal_price": _num(quote.modal_price),
        "modal_price_meaning_en": "most common traded price of the day",
        "modal_price_meaning_hi": "आम भाव — सबसे ज़्यादा बिकने वाला भाव",
        "min_price": _num(quote.min_price),
        "max_price": _num(quote.max_price),
        "unit": "INR per quintal",
        "is_sample": is_sample,
        "sample_note_en": (
            "This is sample / practice data, not a real market price."
            if is_sample
            else None
        ),
        "sample_note_hi": (
            "यह नमूना डेटा है, असली मंडी भाव नहीं।" if is_sample else None
        ),
        **_stale_fields(market_date),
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
    is_sample = any(point.is_sample for point in history.prices) or get_settings().sample_mode
    day = _market_day_phrases(history.data_date)
    return {
        "ok": True,
        "crop": resolved_crop,
        "mandi": resolved_mandi,
        **_name_fields(crop=resolved_crop, mandi=resolved_mandi),
        "data_date": history.data_date.isoformat(),
        "price_day_en": day["en"],
        "price_day_hi": day["hi"],
        "is_today": day["is_today"],
        "window_days": window,
        "points": len(ordered),
        "first_date": first_date.isoformat(),
        "first_modal": first_price,
        "last_date": last_date.isoformat(),
        "last_modal": last_price,
        "change_rupees": round(change, 2),
        "change_pct": round(change_pct, 2),
        "unit": "INR per quintal",
        "is_sample": is_sample,
        "sample_note_en": (
            "This is sample / practice data, not a real market price."
            if is_sample
            else None
        ),
        "sample_note_hi": (
            "यह नमूना डेटा है, असली मंडी भाव नहीं।" if is_sample else None
        ),
        **_stale_fields(history.data_date),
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

    is_sample = any(item.is_sample for item in result.mandis) or get_settings().sample_mode
    day = _market_day_phrases(result.data_date)
    rows = [
        {
            "mandi": item.mandi,
            "mandi_en": item.mandi,
            "mandi_hi": _hindi_label(item.mandi, MANDI_HI),
            "market_date": item.date.isoformat(),
            "modal_price": _num(item.modal_price),
            "arrival_tonnes": _num(item.arrival_tonnes),
            "distance_km": item.distance_km,
            "is_sample": bool(item.is_sample) or get_settings().sample_mode,
            **_stale_fields(item.date),
        }
        for item in result.mandis
    ]
    return {
        "ok": True,
        "crop": result.crop,
        "crop_en": result.crop,
        "crop_hi": _hindi_label(result.crop, CROP_HI),
        "district": result.district,
        "data_date": result.data_date.isoformat(),
        "price_day_en": day["en"],
        "price_day_hi": day["hi"],
        "is_today": day["is_today"],
        "origin_mandi": result.origin_mandi,
        "mandis": rows,
        "unit": "INR per quintal",
        "is_sample": is_sample,
        "sample_note_en": (
            "This is sample / practice data, not a real market price."
            if is_sample
            else None
        ),
        "sample_note_hi": (
            "यह नमूना डेटा है, असली मंडी भाव नहीं।" if is_sample else None
        ),
        **_stale_fields(result.data_date),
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
        "mandi_en": resolved.name,
        "mandi_hi": _hindi_label(resolved.name, MANDI_HI),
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
    """Same Sell/Wait/Watch logic as GET /signal, shaped for the chat agent."""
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

    # Live weather may be unavailable in tests; signal still works without rain.
    rain = resolve_rain_for_mandi(db, resolved_mandi)
    result = build_signal(series, rain_days=rain)
    # No range when Watch is forced by stale / short / sample-only data.
    data_limited = result.expected_range_low is None
    range_en = None
    range_hi = None
    if (
        result.expected_range_low is not None
        and result.expected_range_high is not None
    ):
        low = result.expected_range_low
        high = result.expected_range_high
        range_en = (
            f"₹{low:.0f} – ₹{high:.0f} per quintal over the next 7 days "
            "(expected range, not a promise)"
        )
        range_hi = (
            f"अगले 7 दिनों में ₹{low:.0f} – ₹{high:.0f} प्रति क्विंटल "
            "(अनुमानित सीमा, वादा नहीं)"
        )

    forecast = None
    if result.forecast is not None:
        forecast = {
            "method": result.forecast.method,
            "range_low": result.forecast.range_low,
            "range_high": result.forecast.range_high,
        }
    is_sample = _crop_mandi_is_sample(db, resolved_crop, resolved_mandi)
    day = _market_day_phrases(result.data_date)
    return {
        "ok": True,
        "crop": resolved_crop,
        "mandi": resolved_mandi,
        **_name_fields(crop=resolved_crop, mandi=resolved_mandi),
        "data_date": result.data_date.isoformat(),
        "price_day_en": day["en"],
        "price_day_hi": day["hi"],
        "is_today": day["is_today"],
        "signal": result.signal,
        "confidence": result.confidence,
        "confidence_note_en": result.confidence_note_en,
        "confidence_note_hi": result.confidence_note_hi,
        "expected_range_low": result.expected_range_low,
        "expected_range_high": result.expected_range_high,
        "expected_range_en": range_en,
        "expected_range_hi": range_hi,
        "reasons": [{"en": item.en, "hi": item.hi} for item in result.reasons[:5]],
        "data_limited": data_limited,
        "forecast": forecast,
        "history_days": result.history_days,
        "disclaimer": (
            "Informational only — not a guaranteed financial outcome. "
            "Guidance based on past data. Never promise a future price."
        ),
        "is_sample": is_sample,
        "sample_note_en": (
            "This is sample / practice data, not a real market price."
            if is_sample
            else None
        ),
        "sample_note_hi": (
            "यह नमूना डेटा है, असली मंडी भाव नहीं।" if is_sample else None
        ),
        **_stale_fields(result.data_date),
        # Prefer the signal's stale flag (real history date, not sample rows).
        "is_stale": result.is_stale,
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


def _stale_fields(market_date: dt.date) -> dict[str, Any]:
    """``is_stale`` plus bilingual notes when the latest price is >3 days old."""
    stale = is_price_stale(market_date)
    if not stale:
        return {
            "is_stale": False,
            "stale_note_en": None,
            "stale_note_hi": None,
            "stale_note": None,
        }
    age = (dt.date.today() - market_date).days
    note_en = (
        f"This data is {age} days old (market date {market_date.isoformat()}) "
        "and may not match today's market. Please check with your local mandi."
    )
    note_hi = (
        f"यह डेटा {age} दिन पुराना है (मंडी तिथि {market_date.isoformat()}) "
        "और आज के बाज़ार से मेल नहीं खा सकता। कृपया अपनी स्थानीय मंडी से जाँच करें।"
    )
    return {
        "is_stale": True,
        "stale_note_en": note_en,
        "stale_note_hi": note_hi,
        # English note kept for older prompt/clients.
        "stale_note": note_en,
    }


def _market_day_phrases(market_date: dt.date) -> dict[str, Any]:
    """Natural day labels; non-today includes the calendar date in parentheses."""
    today = dt.date.today()
    delta = (today - market_date).days
    short_en = f"{market_date.day} {_EN_MONTHS_SHORT[market_date.month]}"
    short_hi = f"{market_date.day} {_HI_MONTHS[market_date.month]}"
    if delta == 0:
        return {
            "en": "today's price",
            "hi": "आज का भाव",
            "is_today": True,
            "date_short_en": short_en,
            "date_short_hi": short_hi,
        }
    if delta == 1:
        return {
            "en": f"yesterday's price ({short_en})",
            "hi": f"कल का भाव ({short_hi})",
            "is_today": False,
            "date_short_en": short_en,
            "date_short_hi": short_hi,
        }
    return {
        "en": f"price from {short_en}",
        "hi": f"{short_hi} का भाव",
        "is_today": False,
        "date_short_en": short_en,
        "date_short_hi": short_hi,
    }


def _crop_mandi_is_sample(db: Session, crop: str, mandi: str) -> bool:
    if get_settings().sample_mode:
        return True
    row = db.scalars(
        select(Price)
        .where(Price.commodity == crop, Price.market == mandi)
        .order_by(Price.date.desc())
        .limit(1)
    ).first()
    return bool(row and getattr(row, "is_sample", False))


def _name_fields(*, crop: str, mandi: str) -> dict[str, str]:
    """English + Hindi display names. API ``crop``/``mandi`` stay English."""
    crop_hi = _hindi_label(crop, CROP_HI)
    mandi_hi = _hindi_label(mandi, MANDI_HI)
    return {
        "crop_en": crop,
        "crop_hi": crop_hi,
        "mandi_en": mandi,
        "mandi_hi": mandi_hi,
        # Kept for dropdown-style bilingual display if a client wants it.
        "crop_bilingual": f"{crop} / {crop_hi}" if crop_hi != crop else crop,
        "mandi_bilingual": f"{mandi} / {mandi_hi}" if mandi_hi != mandi else mandi,
    }


def _hindi_label(name: str, hi_map: dict[str, str]) -> str:
    """Hindi display name when known; otherwise the stored English name."""
    text = name.strip()
    if not text:
        return text
    folded = text.casefold()
    hindi = hi_map.get(folded)
    if hindi is None:
        for key, value in sorted(hi_map.items(), key=lambda item: -len(item[0])):
            if folded == key or folded.startswith(f"{key} ") or f" {key}" in folded:
                hindi = value
                break
    return hindi or text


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
