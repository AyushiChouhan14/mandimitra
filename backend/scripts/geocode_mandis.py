"""Fill mandi latitude/longitude from Open-Meteo or a manual CSV.

Never invents coordinates. Run from ``backend``:

    python scripts/geocode_mandis.py

Reads ``backend/data/manual_coords.csv`` first (market,district,state,latitude,longitude).
Then geocodes markets from the prices table that are missing coords.
"""

from __future__ import annotations

import csv
import json
import sys
import time
from collections.abc import Callable, Sequence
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
DEFAULT_MANUAL_CSV = BACKEND_DIR / "data" / "manual_coords.csv"
REQUEST_DELAY_SECONDS = 0.35
MAX_ATTEMPTS = 4
_RETRY_STATUSES = {429, 500, 502, 503}


@dataclass(frozen=True)
class MarketKey:
    market: str
    district: str
    state: str


@dataclass(frozen=True)
class GeoHit:
    latitude: float
    longitude: float
    source: str  # market | district_fallback | manual


@dataclass
class GeocodeSummary:
    manual: int = 0
    market_match: int = 0
    district_fallback: int = 0
    skipped_filled: int = 0
    skipped_checked: int = 0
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
            headers={"Accept": "application/json", "User-Agent": "MandiMitra/0.1"},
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


def load_manual_coords(path: Path) -> dict[MarketKey, GeoHit]:
    """Load hand-edited coordinates. Invalid rows are skipped — nothing is invented."""
    if not path.is_file():
        return {}
    hits: dict[MarketKey, GeoHit] = {}
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        required = {"market", "district", "state", "latitude", "longitude"}
        if reader.fieldnames is None or not required.issubset(set(reader.fieldnames)):
            raise ValueError(
                "manual_coords.csv must have columns "
                "market,district,state,latitude,longitude"
            )
        for row in reader:
            market = (row.get("market") or "").strip()
            district = (row.get("district") or "").strip()
            state = (row.get("state") or "").strip()
            lat_raw = (row.get("latitude") or "").strip()
            lon_raw = (row.get("longitude") or "").strip()
            if not market or not district or not state or not lat_raw or not lon_raw:
                continue
            try:
                latitude = float(lat_raw)
                longitude = float(lon_raw)
            except ValueError:
                continue
            hits[MarketKey(market=market, district=district, state=state)] = GeoHit(
                latitude=latitude,
                longitude=longitude,
                source="manual",
            )
    return hits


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


def upsert_coords(session: Session, key: MarketKey, hit: GeoHit) -> None:
    row = find_mandi(session, key)
    if row is None:
        row = Mandi(
            name=key.market,
            district=key.district,
            state=key.state,
            latitude=hit.latitude,
            longitude=hit.longitude,
            coord_source=hit.source,
            coord_checked=True,
        )
        session.add(row)
        return
    row.latitude = hit.latitude
    row.longitude = hit.longitude
    row.coord_source = hit.source
    row.coord_checked = True


def mark_checked_without_coords(session: Session, key: MarketKey) -> None:
    row = find_mandi(session, key)
    if row is None:
        session.add(
            Mandi(
                name=key.market,
                district=key.district,
                state=key.state,
                latitude=None,
                longitude=None,
                coord_source=None,
                coord_checked=True,
            )
        )
        return
    row.coord_checked = True


def pick_india_result(
    results: Sequence[dict[str, object]],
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


def resolve_market(
    client: GeocodeClient,
    key: MarketKey,
) -> GeoHit | None:
    market_query = f"{key.market}, {key.district}, {key.state}"
    market_hit = pick_india_result(client.search(market_query), state=key.state)
    if market_hit is not None:
        return GeoHit(
            latitude=float(market_hit["latitude"]),
            longitude=float(market_hit["longitude"]),
            source="market",
        )

    district_query = f"{key.district}, {key.state}"
    district_hit = pick_india_result(client.search(district_query), state=key.state)
    if district_hit is None:
        district_hit = pick_india_result(client.search(key.district), state=key.state)
    if district_hit is not None:
        return GeoHit(
            latitude=float(district_hit["latitude"]),
            longitude=float(district_hit["longitude"]),
            source="district_fallback",
        )
    return None


def run_geocode(
    *,
    session_factory: sessionmaker[Session],
    client: GeocodeClient,
    manual_path: Path = DEFAULT_MANUAL_CSV,
) -> GeocodeSummary:
    summary = GeocodeSummary()
    manual = load_manual_coords(manual_path)

    with session_factory() as session:
        ensure_mandi_coord_columns(session.get_bind())  # type: ignore[arg-type]
        markets = distinct_markets(session)
        for key, hit in manual.items():
            upsert_coords(session, key, hit)
            summary.manual += 1
        session.commit()

        for key in markets:
            existing = find_mandi(session, key)
            if key in manual:
                continue
            if existing is not None and _filled(existing):
                summary.skipped_filled += 1
                continue
            if existing is not None and bool(existing.coord_checked) and not _filled(existing):
                summary.skipped_checked += 1
                continue

            hit = resolve_market(client, key)
            if hit is None:
                mark_checked_without_coords(session, key)
                summary.not_found.append(f"{key.market} | {key.district} | {key.state}")
                session.commit()
                continue
            upsert_coords(session, key, hit)
            if hit.source == "market":
                summary.market_match += 1
            else:
                summary.district_fallback += 1
            session.commit()

    return summary


def _filled(row: Mandi) -> bool:
    return row.latitude is not None and row.longitude is not None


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
    for suffix in (" state", " pradesh"):
        if text.endswith(suffix) and suffix != " pradesh":
            text = text[: -len(suffix)].strip()
    return " ".join(text.split())


def summary_dict(summary: GeocodeSummary) -> dict[str, object]:
    return {
        "manual": summary.manual,
        "market_match": summary.market_match,
        "district_fallback": summary.district_fallback,
        "skipped_filled": summary.skipped_filled,
        "skipped_checked": summary.skipped_checked,
        "not_found_count": len(summary.not_found or []),
        "not_found": summary.not_found or [],
    }


def main() -> int:
    init_db()
    ensure_mandi_coord_columns(engine)
    try:
        with OpenMeteoGeocoder() as client:
            summary = run_geocode(
                session_factory=SessionLocal,
                client=client,
                manual_path=DEFAULT_MANUAL_CSV,
            )
    except Exception as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, indent=2, sort_keys=True))
        return 1

    payload = summary_dict(summary)
    payload["status"] = "ok"
    print(json.dumps(payload, indent=2, sort_keys=True))
    print()
    print(
        f"Matched market: {summary.market_match}; "
        f"district fallback: {summary.district_fallback}; "
        f"manual: {summary.manual}; "
        f"not found: {len(summary.not_found or [])}"
    )
    if summary.not_found:
        print("Not found:")
        for line in summary.not_found:
            print(f"  - {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
