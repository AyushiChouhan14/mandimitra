"""Open-Meteo 7-day forecast helper. No API key. Never invents numbers."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from typing import Any

import httpx

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
CACHE_TTL_SECONDS = 30 * 60
REQUEST_TIMEOUT_SECONDS = 15.0
MAX_ATTEMPTS = 3
_RETRY_STATUSES = {429, 500, 502, 503}
RAIN_PROB_THRESHOLD = 60
RAIN_MM_THRESHOLD = 10.0
LOOKAHEAD_DAYS = 3

USER_AGENT = "MandiMitra/0.1 (farm weather strip; Open-Meteo)"


class WeatherError(Exception):
    """Open-Meteo request or response could not be used."""


@dataclass(frozen=True)
class ForecastDay:
    date: str
    temp_max: float
    temp_min: float
    rain_probability: int
    rain_mm: float


@dataclass(frozen=True)
class RainWarning:
    active: bool
    reason_en: str
    reason_hi: str


@dataclass
class _CacheEntry:
    expires_at: float
    days: list[ForecastDay]


_cache: dict[tuple[float, float], _CacheEntry] = {}
_cache_lock = Lock()


def clear_weather_cache() -> None:
    with _cache_lock:
        _cache.clear()


def rain_warning_for(days: list[ForecastDay]) -> RainWarning:
    """Flag heavy rain in the next three forecast days."""
    window = days[:LOOKAHEAD_DAYS]
    for day in window:
        if day.rain_probability >= RAIN_PROB_THRESHOLD or day.rain_mm >= RAIN_MM_THRESHOLD:
            return RainWarning(
                active=True,
                reason_en=(
                    "Heavy rain expected in the next 3 days. "
                    "It can affect transport and storage."
                ),
                reason_hi=(
                    "अगले 3 दिनों में भारी बारिश की संभावना है। "
                    "इससे परिवहन और भंडारण प्रभावित हो सकता है।"
                ),
            )
    return RainWarning(active=False, reason_en="", reason_hi="")


def fetch_forecast(
    latitude: float,
    longitude: float,
    *,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.time,
) -> list[ForecastDay]:
    """Return a 7-day daily forecast. Uses a 30-minute in-memory cache."""
    key = (_round_coord(latitude), _round_coord(longitude))
    cached = _cache_get(key, now=now)
    if cached is not None:
        return cached

    owns_client = client is None
    http = client or httpx.Client(
        timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS),
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        payload = _request_forecast(http, latitude, longitude, sleep=sleep)
        days = parse_forecast_payload(payload)
    finally:
        if owns_client:
            http.close()

    _cache_set(key, days, now=now)
    return days


def parse_forecast_payload(payload: dict[str, Any]) -> list[ForecastDay]:
    daily = payload.get("daily")
    if not isinstance(daily, dict):
        raise WeatherError("Open-Meteo response is missing daily forecast data.")

    dates = daily.get("time")
    maxima = daily.get("temperature_2m_max")
    minima = daily.get("temperature_2m_min")
    probs = daily.get("precipitation_probability_max")
    rains = daily.get("precipitation_sum")
    if not (
        isinstance(dates, list)
        and isinstance(maxima, list)
        and isinstance(minima, list)
        and isinstance(probs, list)
        and isinstance(rains, list)
    ):
        raise WeatherError("Open-Meteo daily arrays are incomplete.")

    length = min(len(dates), len(maxima), len(minima), len(probs), len(rains), 7)
    if length == 0:
        raise WeatherError("Open-Meteo returned no forecast days.")

    days: list[ForecastDay] = []
    for index in range(length):
        date = dates[index]
        if not isinstance(date, str) or not date.strip():
            raise WeatherError("Open-Meteo returned an invalid forecast date.")
        days.append(
            ForecastDay(
                date=date.strip()[:10],
                temp_max=_as_float(maxima[index], "temp_max"),
                temp_min=_as_float(minima[index], "temp_min"),
                rain_probability=_as_int(probs[index], "rain_probability"),
                rain_mm=_as_float(rains[index], "rain_mm"),
            )
        )
    return days


def _request_forecast(
    http: httpx.Client,
    latitude: float,
    longitude: float,
    *,
    sleep: Callable[[float], None],
) -> dict[str, Any]:
    delay = 0.5
    last_error: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = http.get(
                FORECAST_URL,
                params={
                    "latitude": latitude,
                    "longitude": longitude,
                    "daily": (
                        "temperature_2m_max,temperature_2m_min,"
                        "precipitation_probability_max,precipitation_sum"
                    ),
                    "forecast_days": 7,
                    "timezone": "Asia/Kolkata",
                },
            )
        except httpx.TimeoutException:
            last_error = WeatherError("Open-Meteo request timed out")
            if attempt == MAX_ATTEMPTS:
                break
            sleep(delay)
            delay *= 2
            continue
        except httpx.HTTPError:
            last_error = WeatherError("Open-Meteo request failed")
            if attempt == MAX_ATTEMPTS:
                break
            sleep(delay)
            delay *= 2
            continue

        if response.status_code in _RETRY_STATUSES:
            last_error = WeatherError(
                f"Open-Meteo is temporarily unavailable (HTTP {response.status_code})"
            )
            if attempt == MAX_ATTEMPTS:
                break
            sleep(delay)
            delay *= 2
            continue

        if response.status_code >= 400:
            raise WeatherError(f"Open-Meteo request failed (HTTP {response.status_code})")

        try:
            payload = response.json()
        except ValueError as exc:
            raise WeatherError("Open-Meteo returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise WeatherError("Open-Meteo returned an invalid response")
        return payload

    if last_error is not None:
        raise last_error
    raise WeatherError("Open-Meteo request failed")


def _cache_get(
    key: tuple[float, float],
    *,
    now: Callable[[], float],
) -> list[ForecastDay] | None:
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None:
            return None
        if entry.expires_at <= now():
            del _cache[key]
            return None
        return list(entry.days)


def _cache_set(
    key: tuple[float, float],
    days: list[ForecastDay],
    *,
    now: Callable[[], float],
) -> None:
    with _cache_lock:
        _cache[key] = _CacheEntry(expires_at=now() + CACHE_TTL_SECONDS, days=list(days))


def _round_coord(value: float) -> float:
    return round(float(value), 4)


def _as_float(value: object, label: str) -> float:
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise WeatherError(f"Open-Meteo returned an invalid {label}") from exc


def _as_int(value: object, label: str) -> int:
    if value is None:
        return 0
    try:
        return int(round(float(value)))
    except (TypeError, ValueError) as exc:
        raise WeatherError(f"Open-Meteo returned an invalid {label}") from exc
