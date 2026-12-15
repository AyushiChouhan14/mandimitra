"""Write clearly labelled sample mandi prices to ``backend/sample.db`` only.

Never writes to DATABASE_URL. Refuses to run when DATABASE_URL points at a
live (PostgreSQL / non-sample) database.

Run from ``backend``:

    python scripts/seed_sample.py
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
from decimal import Decimal
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db import Base, create_db_engine, is_live_database_url
from app.models import Mandi, Price

SAMPLE_DB_PATH = BACKEND_DIR / "sample.db"
SAMPLE_DATABASE_URL = f"sqlite:///{SAMPLE_DB_PATH}"

STATE = "Madhya Pradesh"
DAYS = 60

# Five crops × a few mandis. Prices are synthetic and must never be shown as live.
CROPS: list[tuple[str, str, float]] = [
    ("Wheat", "Local", 2400.0),
    ("Soyabean", "Soyabeen", 7200.0),
    ("Gram", "Average", 5200.0),
    ("Mustard", "Sarson", 6100.0),
    ("Masur Dal", "Local", 6800.0),
]

MANDIS: list[tuple[str, str, float, float]] = [
    ("Indore APMC", "Indore", 22.7196, 75.8577),
    ("Sanwer APMC", "Indore", 22.9740, 75.8270),
    ("Bhopal APMC", "Bhopal", 23.2599, 77.4126),
    ("Ujjain APMC", "Ujjain", 23.1765, 75.7885),
]


def refuse_live_database_url() -> str | None:
    """Return an error message when DATABASE_URL points at the live database."""
    raw = os.getenv("DATABASE_URL", "").strip()
    if not raw:
        return None
    if is_live_database_url(raw):
        return (
            "Refusing to run seed_sample.py while DATABASE_URL points at a live "
            "database. Unset DATABASE_URL (or point SAMPLE_MODE at sample.db only), "
            f"then retry. Sample data is written only to {SAMPLE_DB_PATH}."
        )
    return None


def _modal_for_day(base: float, day_index: int, mandi_index: int, crop_index: int) -> float:
    seasonal = 40.0 * math.sin((day_index + crop_index * 7) / 9.0)
    mandi_bias = (mandi_index - 1.5) * 35.0
    weekly = 25.0 * math.sin((day_index + mandi_index) / 3.5)
    return round(base + seasonal + mandi_bias + weekly, 2)


def seed_sample_db(*, database_url: str = SAMPLE_DATABASE_URL) -> dict[str, object]:
    if database_url != SAMPLE_DATABASE_URL and "sample.db" not in database_url:
        raise RuntimeError("seed_sample.py may only write to backend/sample.db.")

    path = Path(database_url.removeprefix("sqlite:///"))
    if path.exists():
        path.unlink()

    engine = create_db_engine(database_url)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    end = dt.date.today()
    start = end - dt.timedelta(days=DAYS - 1)
    price_rows = 0

    with factory() as session:
        _insert_mandis(session)
        for day_index in range(DAYS):
            day = start + dt.timedelta(days=day_index)
            for crop_index, (commodity, variety, base) in enumerate(CROPS):
                for mandi_index, (market, district, _lat, _lon) in enumerate(MANDIS):
                    modal = _modal_for_day(base, day_index, mandi_index, crop_index)
                    minimum = round(modal - 80.0 - mandi_index * 5, 2)
                    maximum = round(modal + 90.0 + crop_index * 3, 2)
                    session.add(
                        Price(
                            date=day,
                            state=STATE,
                            district=district,
                            market=market,
                            commodity=commodity,
                            variety=variety,
                            min_price=Decimal(f"{minimum:.2f}"),
                            max_price=Decimal(f"{maximum:.2f}"),
                            modal_price=Decimal(f"{modal:.2f}"),
                            arrival_tonnes=Decimal(f"{20 + mandi_index * 3 + (day_index % 7):.3f}"),
                            is_sample=True,
                        )
                    )
                    price_rows += 1
        session.commit()

    engine.dispose()
    return {
        "status": "ok",
        "database": str(SAMPLE_DB_PATH),
        "prices": price_rows,
        "mandis": len(MANDIS),
        "crops": [name for name, _variety, _base in CROPS],
        "days": DAYS,
        "date_start": start.isoformat(),
        "date_end": end.isoformat(),
        "label": "SAMPLE DATA",
    }


def _insert_mandis(session: Session) -> None:
    for market, district, latitude, longitude in MANDIS:
        session.add(
            Mandi(
                name=market,
                state=STATE,
                district=district,
                latitude=latitude,
                longitude=longitude,
                coord_source="exact",
                coord_checked=True,
            )
        )


def main() -> int:
    # Honor only a DATABASE_URL already in the process environment. Do not pull
    # DATABASE_URL from .env here — that file is for the live API, while this
    # script always writes sample.db only.
    refused = refuse_live_database_url()
    if refused is not None:
        print(json.dumps({"status": "error", "message": refused}, indent=2))
        return 1

    try:
        summary = seed_sample_db()
    except Exception as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, indent=2))
        return 1

    print(json.dumps(summary, indent=2, sort_keys=True))
    print()
    print(
        f"Wrote {summary['prices']} SAMPLE price rows "
        f"({summary['days']} days × {len(CROPS)} crops × {len(MANDIS)} mandis) "
        f"to {SAMPLE_DB_PATH}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
