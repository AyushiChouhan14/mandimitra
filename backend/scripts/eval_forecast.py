"""Compare the simple MA+trend model vs the baseline using MAE on held-out days.

Run from ``backend``:

    python scripts/eval_forecast.py --crop Soyabean --mandi Bhopal
    python scripts/eval_forecast.py --crop Wheat --mandi "Indore"

Baseline: tomorrow's price = today's price.
Model: midpoint of the 7-day / 30-day MA + slope range (one-step ahead).

If there is too little stored history, prints a clear message and exits
without inventing numbers.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.forecast import (  # noqa: E402
    evaluate_mae,
    load_daily_series,
    real_history,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate forecast MAE vs baseline (tomorrow = today)."
    )
    parser.add_argument("--crop", required=True, help="Stored commodity name.")
    parser.add_argument("--mandi", required=True, help="Stored market / mandi name.")
    parser.add_argument("--holdout-days", type=int, default=None)
    args = parser.parse_args()

    from app.db import SessionLocal, init_db

    init_db()
    with SessionLocal() as session:
        series = load_daily_series(session, args.crop, args.mandi)

    real = real_history(series)
    usable = real if real else series
    if len(usable) < 10:
        print(
            f"Not enough history to evaluate forecasts for {args.crop} at {args.mandi}.\n"
            f"Have {len(usable)} daily point(s); need at least 10 real market days.\n"
            "Refusing to invent sample numbers — load more prices and try again.",
            file=sys.stderr,
        )
        return 1

    try:
        summary = evaluate_mae(usable, holdout_days=args.holdout_days)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    payload = {
        "status": "ok",
        "source": f"database:{args.crop}@{args.mandi}",
        "history_days": len(usable),
        "real_history_days": len(real),
        **summary,
        "note": (
            "Baseline predicts tomorrow = today. "
            "Model uses 7-day/30-day moving averages + recent slope (range midpoint for MAE)."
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
