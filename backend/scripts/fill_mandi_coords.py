"""Ensure mandi rows exist and fill missing coordinates.

Never invents coordinates. Uses Open-Meteo geocoding with rate limits.

Run from ``backend``:

    python scripts/fill_mandi_coords.py

``coord_source`` is ``exact`` (market-level hit) or ``district_centre``
(district lookup). Existing legacy labels are normalised to those two.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db import SessionLocal, engine, init_db
from app.models import Mandi, Price
from app.services.mandi_schema import ensure_mandi_coord_columns

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
REQUEST_DELAY_SECONDS = 0.4
MAX_ATTEMPTS = 4
_RETRY_STATUSES = {429, 500, 502, 503}

_EXACT_ALIASES = {"exact", "market", "manual"}
_DISTRICT_ALIASES = {"district_centre", "district_fallback", "district_center"}


@dataclass(frozen=True)
class MarketKey:
    market: str
    district: str
    state: str


@dataclass(frozen=True)
class GeoHit:
    latitude: float
    longitude: float
    source: str  # exact | district_centre


@dataclass
class FillSummary:
    ensured_rows: int = 0
    exact: int = 0
    district_centre: int = 0
    remapped: int = 0
    skipped_filled: int = 0
    not_found: list[str] | None = None

    def __post_init__(self) -> None:
        if self.not_found is None:
            self.not_found = []


class GeocodeClient(Protocol):
    def search(self, name: str) -> list[dict[str, object]]:
        """Return Open-Meteo result objects for India, or an empty list."""


class OpenMeteoGeocoder:
    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        delay_seconds: float = REQUEST_DELAY_SECONDS,
        max_attempts: int = MAX_ATTEMPTS,
    ) -> None:
        self._owns_client = client is None
        self._http = client or httpx.Client(
            timeout=httpx.Timeout(20.0),
            headers={
                "Accept": "application/json",
                "User-Agent": "MandiMitra/0.1 (mandi coordinate fill; local farming tool)",
            },
        )
        self._sleep = sleep
        self._delay = delay_seconds
        self._max_attempts = max_attempts

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> OpenMeteoGeocoder:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def search(self, name: str) -> list[dict[str, object]]:
        query = name.strip()
        if not query:
            return []
        delay = self._delay
        last_error: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = self._http.get(
                    GEOCODE_URL,
                    params={
                        "name": query,
                        "count": 10,
                        "language": "en",
                        "format": "json",
                        "countryCode": "IN",
                    },
                )
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt == self._max_attempts:
                    break
                self._sleep(min(delay, 5.0))
                delay *= 2
                continue

            if response.status_code in _RETRY_STATUSES:
                if attempt == self._max_attempts:
                    response.raise_for_status()
                self._sleep(min(delay, 5.0))
                delay *= 2
                continue
            response.raise_for_status()
            self._sleep(self._delay)
            payload = response.json()
            results = payload.get("results") if isinstance(payload, dict) else None
            if not isinstance(results, list):
                return []
            return [row for row in results if isinstance(row, dict)]

        if last_error is not None:
            raise last_error
        return []


def distinct_markets(session: Session) -> list[MarketKey]:
    rows = session.execute(
        select(Price.market, Price.district, Price.state)
        .distinct()
        .order_by(Price.state, Price.district, Price.market)
    ).all()
    return [
        MarketKey(market=str(market), district=str(district), state=str(state))
        for market, district, state in rows
    ]


def find_mandi(session: Session, key: MarketKey) -> Mandi | None:
    return session.scalars(
        select(Mandi)
        .where(
            Mandi.name == key.market,
            Mandi.district == key.district,
            Mandi.state == key.state,
        )
        .limit(1)
    ).first()


def ensure_mandi_row(session: Session, key: MarketKey) -> tuple[Mandi, bool]:
    """Return the mandi row and whether it was newly created."""
    row = find_mandi(session, key)
    if row is not None:
        return row, False
    row = Mandi(
        name=key.market,
        district=key.district,
        state=key.state,
        latitude=None,
        longitude=None,
        coord_source=None,
        coord_checked=False,
    )
    session.add(row)
    session.flush()
    return row, True


def normalize_coord_source(value: str | None) -> str | None:
    if value is None:
        return None
    raw = value.strip().casefold()
    if raw in _EXACT_ALIASES:
        return "exact"
    if raw in _DISTRICT_ALIASES:
        return "district_centre"
    return value


def _filled(row: Mandi) -> bool:
    return row.latitude is not None and row.longitude is not None


def pick_india_result(
    results: list[dict[str, object]],
    *,
    state: str,
) -> dict[str, object] | None:
    india = [
        row
        for row in results
        if str(row.get("country_code") or "").upper() == "IN"
        or str(row.get("country") or "").casefold() == "india"
    ]
    if not india:
        return None
    preferred = [row for row in india if _state_matches(row.get("admin1"), state)]
    pool = preferred or india
    for row in pool:
        if _has_coords(row):
            return row
    return None


def resolve_district_centre(
    client: GeocodeClient,
    *,
    district: str,
    state: str,
    cache: dict[tuple[str, str], GeoHit | None],
) -> GeoHit | None:
    cache_key = (district.casefold(), state.casefold())
    if cache_key in cache:
        return cache[cache_key]

    district_query = f"{district}, {state}, India"
    district_hit = pick_india_result(client.search(district_query), state=state)
    if district_hit is None:
        district_hit = pick_india_result(
            client.search(f"{district}, {state}"),
            state=state,
        )
    if district_hit is None:
        cache[cache_key] = None
        return None
    hit = GeoHit(
        latitude=float(district_hit["latitude"]),
        longitude=float(district_hit["longitude"]),
        source="district_centre",
    )
    cache[cache_key] = hit
    return hit


def resolve_coords(
    client: GeocodeClient,
    key: MarketKey,
    *,
    district_cache: dict[tuple[str, str], GeoHit | None],
) -> GeoHit | None:
    """Fill missing coords from the district centre (cached per district/state).

    Market-level ``exact`` points come from prior geocodes or manual data; this
    script does not invent finer points than the district centre lookup.
    """
    return resolve_district_centre(
        client,
        district=key.district,
        state=key.state,
        cache=district_cache,
    )


def run_fill(
    *,
    session_factory: sessionmaker[Session],
    client: GeocodeClient,
) -> FillSummary:
    summary = FillSummary()
    district_cache: dict[tuple[str, str], GeoHit | None] = {}
    with session_factory() as session:
        ensure_mandi_coord_columns(session.get_bind())  # type: ignore[arg-type]
        markets = distinct_markets(session)

        for index, key in enumerate(markets, start=1):
            row, created = ensure_mandi_row(session, key)
            if created:
                summary.ensured_rows += 1

            if _filled(row):
                normalised = normalize_coord_source(row.coord_source)
                if normalised is not None and normalised != row.coord_source:
                    row.coord_source = normalised
                    summary.remapped += 1
                elif row.coord_source is None:
                    row.coord_source = "exact"
                    summary.remapped += 1
                row.coord_checked = True
                summary.skipped_filled += 1
                continue

            hit = resolve_coords(client, key, district_cache=district_cache)
            if hit is None:
                row.coord_checked = True
                summary.not_found.append(f"{key.market} | {key.district} | {key.state}")
            else:
                row.latitude = hit.latitude
                row.longitude = hit.longitude
                row.coord_source = hit.source
                row.coord_checked = True
                if hit.source == "exact":
                    summary.exact += 1
                else:
                    summary.district_centre += 1

            if index % 50 == 0:
                session.commit()
                print(
                    f"progress: {index}/{len(markets)} "
                    f"(exact +{summary.exact}, district_centre +{summary.district_centre}, "
                    f"ensured {summary.ensured_rows})",
                    flush=True,
                )

        session.commit()

    return summary


def _has_coords(row: dict[str, object]) -> bool:
    try:
        float(row["latitude"])  # type: ignore[arg-type]
        float(row["longitude"])  # type: ignore[arg-type]
    except (KeyError, TypeError, ValueError):
        return False
    return True


def _state_matches(admin1: object, state: str) -> bool:
    if not isinstance(admin1, str) or not admin1.strip():
        return False
    left = _normalize_place(admin1)
    right = _normalize_place(state)
    return left == right or left.startswith(right) or right.startswith(left)


def _normalize_place(value: str) -> str:
    text = value.casefold().strip()
    return " ".join(text.split())


def summary_dict(summary: FillSummary) -> dict[str, object]:
    return {
        "ensured_rows": summary.ensured_rows,
        "exact": summary.exact,
        "district_centre": summary.district_centre,
        "remapped": summary.remapped,
        "skipped_filled": summary.skipped_filled,
        "not_found_count": len(summary.not_found or []),
        "not_found": summary.not_found or [],
    }


def count_with_coords(session_factory: sessionmaker[Session]) -> tuple[int, int]:
    with session_factory() as session:
        rows = list(session.scalars(select(Mandi)).all())
        total = len(rows)
        with_coords = sum(1 for row in rows if row.latitude is not None and row.longitude is not None)
    return with_coords, total


def main() -> int:
    init_db()
    ensure_mandi_coord_columns(engine)
    try:
        with OpenMeteoGeocoder() as client:
            summary = run_fill(session_factory=SessionLocal, client=client)
    except Exception as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, indent=2, sort_keys=True))
        return 1

    with_coords, total = count_with_coords(SessionLocal)
    payload = summary_dict(summary)
    payload["status"] = "ok"
    payload["mandis_with_coords"] = with_coords
    payload["mandis_total"] = total
    print(json.dumps(payload, indent=2, sort_keys=True))
    print()
    print(
        f"Mandis with coordinates: {with_coords} / {total} "
        f"(exact +{summary.exact}, district_centre +{summary.district_centre}, "
        f"remapped {summary.remapped}, not found {len(summary.not_found or [])})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
