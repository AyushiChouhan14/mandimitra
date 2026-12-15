"""Read-only coverage report for prices + ingest_state_days.

Prints, for each date and state: row count, distinct markets, distinct
commodities, and complete/partial status. Warns when a date has fewer states
than INGEST_STATES.

Never writes. Never prints secrets.

    cd backend
    source .venv/bin/activate
    DATABASE_URL=sqlite:///./mandimitra.db python scripts/coverage_report.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.db import normalize_database_url
from app.models import IngestStateDay, Price
from app.services.ingest_coverage import COMPLETE, PARTIAL
from scripts.ingest import states_from_env


def main() -> int:
    settings = get_settings()
    url = normalize_database_url(settings.resolved_database_url())
    parsed = urlparse(url)
    scheme = parsed.scheme.split("+")[0]
    host = parsed.hostname or "(local-file)"
    db_name = (parsed.path or "").lstrip("/").split("?")[0] or "(none)"
    print(f"database: dialect={scheme} host={host} db={db_name}")
    print(f"DATA_GOV_API_KEY: {'set' if os.getenv('DATA_GOV_API_KEY', '').strip() else 'unset'}")

    expected_states = states_from_env()
    print(f"INGEST_STATES ({len(expected_states)}): {', '.join(expected_states)}")
    print("--- coverage by date × state ---")

    engine = create_engine(url)
    factory = sessionmaker(bind=engine, autoflush=False)
    try:
        with factory() as session:
            _print_report(session, expected_states=expected_states)
    finally:
        engine.dispose()
    return 0


def _print_report(session: Session, *, expected_states: list[str]) -> None:
    price_rows = session.execute(
        select(
            Price.date,
            Price.state,
            func.count().label("rows"),
            func.count(func.distinct(Price.market)).label("markets"),
            func.count(func.distinct(Price.commodity)).label("commodities"),
        )
        .group_by(Price.date, Price.state)
        .order_by(Price.date, Price.state)
    ).all()

    status_rows = session.scalars(select(IngestStateDay)).all()
    status_map = {(row.data_date, row.state): row.status for row in status_rows}

    if not price_rows:
        print("(no price rows)")
        return

    print(
        f"{'date':<12} {'state':<22} {'rows':>7} {'markets':>8} "
        f"{'commodities':>11} {'status':<10}"
    )
    dates_seen: dict[object, set[str]] = {}
    for row in price_rows:
        status = status_map.get((row.date, row.state)) or "unknown"
        print(
            f"{row.date!s:<12} {row.state:<22} {row.rows:>7} {row.markets:>8} "
            f"{row.commodities:>11} {status:<10}"
        )
        dates_seen.setdefault(row.date, set()).add(row.state)

    print("--- warnings ---")
    expected = {name.strip() for name in expected_states if name.strip()}
    warned = False
    for day, present in sorted(dates_seen.items(), key=lambda item: str(item[0])):
        missing = sorted(expected - present)
        if missing:
            warned = True
            print(
                f"warning: {day} has {len(present)} state(s); "
                f"fewer than INGEST_STATES ({len(expected)}). missing: {', '.join(missing)}"
            )
        partials = [
            state
            for state in sorted(present)
            if status_map.get((day, state)) == PARTIAL  # type: ignore[arg-type]
        ]
        if partials:
            warned = True
            print(f"warning: {day} partial ingest for: {', '.join(partials)}")
        completes = [
            state
            for state in sorted(present)
            if status_map.get((day, state)) == COMPLETE  # type: ignore[arg-type]
        ]
        if completes and not partials and not missing:
            continue
    if not warned:
        print("(none)")


if __name__ == "__main__":
    raise SystemExit(main())
