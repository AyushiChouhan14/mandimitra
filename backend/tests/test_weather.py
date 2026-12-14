"""Weather service and /weather route tests. Open-Meteo is always mocked."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.db import get_db
from app.main import app
from app.models import Mandi
from app.services import weather as weather_service
from app.services.weather import (
    ForecastDay,
    clear_weather_cache,
    fetch_forecast,
    parse_forecast_payload,
    rain_warning_for,
)


def _daily_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "daily": {
            "time": [
                "2026-12-14",
                "2026-12-15",
                "2026-12-16",
                "2026-12-17",
                "2026-12-18",
                "2026-12-19",
                "2026-12-20",
            ],
            "temperature_2m_max": [30.0, 31.0, 29.5, 28.0, 27.0, 26.5, 26.0],
            "temperature_2m_min": [15.0, 16.0, 14.5, 14.0, 13.5, 13.0, 12.5],
            "precipitation_probability_max": [10, 20, 30, 40, 20, 10, 5],
            "precipitation_sum": [0.0, 1.0, 2.0, 0.5, 0.0, 0.0, 0.0],
        }
    }
    payload["daily"].update(overrides)
    return payload


@pytest.fixture(autouse=True)
def _clear_cache() -> Generator[None, None, None]:
    clear_weather_cache()
    yield
    clear_weather_cache()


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


def test_parse_forecast_payload_returns_seven_days() -> None:
    days = parse_forecast_payload(_daily_payload())
    assert len(days) == 7
    assert days[0].date == "2026-12-14"
    assert days[0].temp_max == 30.0
    assert days[0].temp_min == 15.0
    assert days[0].rain_probability == 10
    assert days[0].rain_mm == 0.0


def test_fetch_forecast_uses_cache_without_second_network_call() -> None:
    calls = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(200, json=_daily_payload())

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as http:
        first = fetch_forecast(22.72, 75.86, client=http, sleep=lambda _d: None)
        second = fetch_forecast(22.72, 75.86, client=http, sleep=lambda _d: None)

    assert calls["count"] == 1
    assert first == second
    assert len(first) == 7


def test_rain_warning_true_when_probability_or_mm_high() -> None:
    by_prob = [
        ForecastDay("2026-12-14", 30.0, 15.0, 65, 1.0),
        ForecastDay("2026-12-15", 30.0, 15.0, 10, 0.0),
        ForecastDay("2026-12-16", 30.0, 15.0, 10, 0.0),
    ]
    by_mm = [
        ForecastDay("2026-12-14", 30.0, 15.0, 10, 12.0),
        ForecastDay("2026-12-15", 30.0, 15.0, 10, 0.0),
        ForecastDay("2026-12-16", 30.0, 15.0, 10, 0.0),
    ]
    for days in (by_prob, by_mm):
        warning = rain_warning_for(days)
        assert warning.active is True
        assert "Heavy rain" in warning.reason_en
        assert "भारी बारिश" in warning.reason_hi


def test_rain_warning_false_when_next_three_days_are_dry() -> None:
    days = [
        ForecastDay("2026-12-14", 30.0, 15.0, 20, 2.0),
        ForecastDay("2026-12-15", 30.0, 15.0, 40, 5.0),
        ForecastDay("2026-12-16", 30.0, 15.0, 50, 9.0),
        ForecastDay("2026-12-17", 30.0, 15.0, 90, 20.0),  # day 4 — ignored
    ]
    warning = rain_warning_for(days)
    assert warning.active is False
    assert warning.reason_en == ""
    assert warning.reason_hi == ""


def test_weather_route_lookup_and_missing_coords(
    session: Session,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session.add_all(
        [
            Mandi(
                name="Indore APMC",
                state="Madhya Pradesh",
                district="Indore",
                latitude=22.72,
                longitude=75.86,
                coord_source="district_centre",
                coord_checked=True,
            ),
            Mandi(
                name="No Coords Mandi",
                state="Madhya Pradesh",
                district="Indore",
                latitude=None,
                longitude=None,
                coord_checked=True,
            ),
        ]
    )
    session.commit()

    def fake_fetch(latitude: float, longitude: float, **_kwargs: object) -> list[ForecastDay]:
        assert latitude == 22.72
        assert longitude == 75.86
        return parse_forecast_payload(
            _daily_payload(
                precipitation_probability_max=[70, 10, 10, 10, 10, 10, 10],
                precipitation_sum=[0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
            )
        )

    monkeypatch.setattr(weather_service, "fetch_forecast", fake_fetch)
    monkeypatch.setattr("app.routes.market.fetch_forecast", fake_fetch)

    missing = client.get("/weather", params={"mandi": "No Coords Mandi"})
    assert missing.status_code == 404
    assert missing.json()["detail"] == "location unavailable for this mandi"

    ok = client.get("/weather", params={"mandi": "Indore APMC"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["mandi"] == "Indore APMC"
    assert body["coord_source"] == "district_centre"
    assert body["rain_warning"] is True
    assert len(body["days"]) == 7
    assert body["days"][0]["temp_max"] == 30.0

    by_coords = client.get("/weather", params={"lat": 22.72, "lon": 75.86})
    assert by_coords.status_code == 200
    assert by_coords.json()["latitude"] == 22.72
