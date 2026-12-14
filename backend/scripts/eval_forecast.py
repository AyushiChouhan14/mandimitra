"""Compare forecast model vs baseline using MAE on held-out days.

Run from ``backend``:

    python scripts/eval_forecast.py
    python scripts/eval_forecast.py --crop Wheat --mandi "Indore APMC"

Uses the live DATABASE_URL when set; otherwise builds a synthetic series so the
script always prints a result. Does not invent live mandi prices for the API.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.forecast import (  # noqa: E402
    DailyPrice,
    evaluate_mae,
    load_daily_series,
)
import datetime as dt  # noqa: E402


def synthetic_series(days: int = 90) -> list[DailyPrice]:
    """Deterministic fake series for offline eval only."""
    start = dt.date(2024, 1, 1)
    rows: list[DailyPrice] = []
    for index in range(days):
        day = start + dt.timedelta(days=index)
        modal = 2000.0 + 40.0 * math.sin(index / 9.0) + 0.8 * index + (index % 5) * 3.0
        rows.append(
            DailyPrice(
                date=day,
                modal=round(modal, 2),
                arrival_tonnes=20.0 + (index % 7),
            )
        )
    return rows


def load_series(crop: str | None, mandi: str | None) -> tuple[list[DailyPrice], str]:
    if crop and mandi:
        from app.db import SessionLocal, init_db

        init_db()
        with SessionLocal() as session:
            series = load_daily_series(session, crop, mandi)
        if len(series) >= 10:
            return series, f"database:{crop}@{mandi}"
        print(
            f"warning: not enough stored rows for {crop} at {mandi} "
            f"({len(series)}); using synthetic series.",
            file=sys.stderr,
        )
    return synthetic_series(), "synthetic"


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate forecast MAE vs baseline.")
    parser.add_argument("--crop", default=None)
    parser.add_argument("--mandi", default=None)
    parser.add_argument("--holdout-days", type=int, default=None)
    args = parser.parse_args()

    series, source = load_series(args.crop, args.mandi)
    summary = evaluate_mae(series, holdout_days=args.holdout_days)
    payload = {
        "status": "ok",
        "source": source,
        "history_days": len(series),
        **summary,
        "note": (
            "Baseline predicts tomorrow = today. "
            "Model uses moving averages + trend, and LightGBM when history allows."
        ),
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    print()
    print(
        f"Held-out days: {summary['holdout_days']} | "
        f"baseline MAE: {summary['baseline_mae']} | "
        f"model MAE: {summary['model_mae']} | "
        f"winner: {summary['winner']} "
        f"({summary['improvement_pct']}% vs baseline)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
