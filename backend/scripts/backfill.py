"""Backfill AGMARKNET prices from the historical resource (Arrival_Date filter).

Dry-run by default: fetches and reports only. Pass ``--commit`` to write.

Uses the same cleaning / name normalisation as ``ingest.py``. New rows always
have ``is_sample=False``. Existing date+market+commodity+variety rows are kept
unchanged (never updated).

Run from ``backend`` so ``app`` can be imported:

    # Dry-run against local SQLite (default last 30 days)
    DATABASE_URL=sqlite:///./backfill-dryrun.db python scripts/backfill.py

    # Narrow window / states
    python scripts/backfill.py --start 2026-11-15 --end 2026-12-14 --states "Madhya Pradesh"

    # Write only after reviewing the comparison + summary
    python scripts/backfill.py --start 2026-11-15 --end 2026-12-14 --commit

Do not point DATABASE_URL at the hosted database until you have reviewed a dry run.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy.orm import Session, sessionmaker

from app.db import SessionLocal, init_db
from app.services.agmarknet import (
    CURRENT_DAILY_RESOURCE_ID,
    HISTORICAL_RESOURCE_ID,
    AgmarknetClient,
    AgmarknetError,
    AgmarknetPage,
    NormalizedPrice,
    build_timeout,
    column_issues,
    format_request_error,
    insert_missing_records,
    normalize_record,
    price_unit_issue,
    redact_sensitive,
    timeout_seconds_from_env,
)
from scripts.ingest import (
    DEFAULT_PAGE_SIZE,
    MAX_ATTEMPTS,
    MAX_PAGE_SIZE,
    max_retries_from_env,
    page_size_from_env,
    states_from_env,
)

DEFAULT_LOOKBACK_DAYS = 30
DEFAULT_REQUEST_PAUSE_SECONDS = 0.35
_RETRY_STATUSES = {429, 500, 502, 503}
_RETRY_MESSAGES = {"AGMARKNET request timed out", "AGMARKNET request failed"}


class PageClient(Protocol):
    def fetch_page(
        self,
        *,
        limit: int,
        offset: int,
        state: str | None = None,
        on_date: dt.date | None = None,
    ) -> AgmarknetPage:
        """Return one validated page."""

    def fetch_json(
        self,
        *,
        limit: int,
        offset: int,
        state: str | None = None,
        on_date: dt.date | None = None,
    ) -> dict[str, Any]:
        """Return one raw JSON page body."""


@dataclass(frozen=True)
class ComparisonReport:
    compare_date: dt.date
    daily_rows: int
    historical_rows: int
    matching_keys: int
    average_modal_diff: float | None
    unit_mismatch: bool
    column_mismatch: bool
    notes: tuple[str, ...]


def client_for_resource(resource_id: str, *, api_key: str | None = None) -> AgmarknetClient:
    """Build a client for a fixed resource id (never prints the key)."""
    key = (api_key if api_key is not None else os.getenv("DATA_GOV_API_KEY", "")).strip()
    if not key:
        raise AgmarknetError("DATA_GOV_API_KEY is not set")
    return AgmarknetClient(
        api_key=key,
        resource_id=resource_id,
        timeout=build_timeout(timeout_seconds_from_env()),
    )


def run_backfill(
    *,
    historical_client: PageClient,
    daily_client: PageClient,
    session_factory: sessionmaker[Session],
    start: dt.date,
    end: dt.date,
    states: Sequence[str],
    commit: bool = False,
    page_size: int = DEFAULT_PAGE_SIZE,
    max_attempts: int = MAX_ATTEMPTS,
    request_pause: float = DEFAULT_REQUEST_PAUSE_SECONDS,
    sleep: Callable[[float], None] | None = None,
    rng: Callable[[], float] = random.random,
    skip_comparison: bool = False,
) -> dict[str, object]:
    """Fetch historical pages for ``start``..``end``. Write only when ``commit`` is True."""
    if sleep is None:
        sleep = time.sleep
    if end < start:
        raise ValueError("end date must be on or after start date")
    if page_size < 1 or page_size > MAX_PAGE_SIZE:
        raise ValueError(f"page_size must be from 1 to {MAX_PAGE_SIZE}")
    if not states:
        raise ValueError("at least one state is required")

    summary: dict[str, object] = {
        "commit": commit,
        "date_end": end.isoformat(),
        "date_start": start.isoformat(),
        "fetched": 0,
        "historical_resource": HISTORICAL_RESOURCE_ID,
        "inserted": 0,
        "mode": "commit" if commit else "dry_run",
        "pages": 0,
        "rejected": 0,
        "retries": 0,
        "skipped_duplicates": 0,
        "source": "agmarknet_historical",
        "states": list(states),
        "status": "ok",
    }

    comparison: ComparisonReport | None = None
    if not skip_comparison:
        _log("comparison: probing daily vs historical for one overlapping day…")
        comparison = compare_overlapping_day(
            daily_client=daily_client,
            historical_client=historical_client,
            state=states[0],
            page_size=page_size,
            max_attempts=max_attempts,
            request_pause=request_pause,
            sleep=sleep,
            rng=rng,
        )
        _print_comparison(comparison)
        summary["comparison"] = _comparison_dict(comparison)
        summary["retries"] = int(summary["retries"])  # comparison retries tracked separately below

    collected: list[NormalizedPrice] = []
    days = _date_range(start, end)
    started = time.monotonic()

    for day_index, day in enumerate(days, start=1):
        for state in states:
            _log(
                f"fetch {day.isoformat()} state={state} "
                f"({day_index}/{len(days)}) elapsed {time.monotonic() - started:.1f}s"
            )
            try:
                records, rejected, pages, retries = _fetch_day_state(
                    historical_client,
                    day=day,
                    state=state,
                    page_size=page_size,
                    max_attempts=max_attempts,
                    request_pause=request_pause,
                    sleep=sleep,
                    rng=rng,
                )
            except AgmarknetError as exc:
                summary["status"] = "error"
                summary["message"] = str(exc)
                if exc.status_code is not None:
                    summary["http_status"] = exc.status_code
                if exc.detail:
                    summary["last_error"] = redact_sensitive(exc.detail)
                summary["fetched"] = len(collected)
                return summary
            collected.extend(records)
            summary["fetched"] = len(collected)
            summary["rejected"] = int(summary["rejected"]) + rejected
            summary["pages"] = int(summary["pages"]) + pages
            summary["retries"] = int(summary["retries"]) + retries

    _log(
        f"planning store: {len(collected)} cleaned rows "
        f"({'COMMIT' if commit else 'DRY RUN — no writes'})"
    )
    with session_factory() as session:
        counts = insert_missing_records(session, collected, commit=commit)
    summary["inserted"] = counts.inserted
    summary["skipped_duplicates"] = counts.skipped_duplicates
    summary["rejected"] = int(summary["rejected"]) + counts.rejected
    if commit:
        _log(
            f"committed: inserted={counts.inserted} "
            f"skipped_duplicates={counts.skipped_duplicates} rejected={counts.rejected}"
        )
    else:
        _log(
            f"dry-run plan: would_insert={counts.inserted} "
            f"skipped_duplicates={counts.skipped_duplicates} rejected={counts.rejected}"
        )
    return summary


def compare_overlapping_day(
    *,
    daily_client: PageClient,
    historical_client: PageClient,
    state: str,
    page_size: int = DEFAULT_PAGE_SIZE,
    max_attempts: int = MAX_ATTEMPTS,
    request_pause: float = DEFAULT_REQUEST_PAUSE_SECONDS,
    sleep: Callable[[float], None] | None = None,
    rng: Callable[[], float] = random.random,
    compare_date: dt.date | None = None,
) -> ComparisonReport:
    """Compare one day present in both resources after cleaning / name normalisation."""
    if sleep is None:
        sleep = time.sleep

    daily_raw, daily_norm, daily_flags = _fetch_series_raw(
        daily_client,
        state=state,
        on_date=None,
        page_size=page_size,
        max_attempts=max_attempts,
        request_pause=request_pause,
        sleep=sleep,
        rng=rng,
        label="daily",
    )
    if compare_date is None:
        if not daily_norm:
            raise AgmarknetError(
                "Daily resource returned no rows; cannot pick an overlapping comparison day."
            )
        compare_date = max(record.date for record in daily_norm)

    daily_on_day = [row for row in daily_norm if row.date == compare_date]

    _hist_raw, hist_norm, hist_flags = _fetch_series_raw(
        historical_client,
        state=state,
        on_date=compare_date,
        page_size=page_size,
        max_attempts=max_attempts,
        request_pause=request_pause,
        sleep=sleep,
        rng=rng,
        label="historical",
    )
    del daily_raw, _hist_raw

    daily_map = {_match_key(row): row for row in daily_on_day}
    hist_map = {_match_key(row): row for row in hist_norm}
    shared = set(daily_map) & set(hist_map)
    diffs: list[Decimal] = []
    for key in shared:
        left = daily_map[key].modal_price
        right = hist_map[key].modal_price
        if left is None or right is None:
            continue
        diffs.append(abs(left - right))
    average_diff = float(sum(diffs) / len(diffs)) if diffs else None

    notes = list(dict.fromkeys([*daily_flags, *hist_flags]))
    unit_mismatch = any("price_unit is not rupees per quintal" in note for note in notes)
    column_mismatch = any(
        note.startswith("missing column") or "missing price" in note for note in notes
    )
    if unit_mismatch:
        notes.insert(0, "FLAG: unit mismatch — prices must be rupees per quintal")
    if column_mismatch:
        notes.insert(0, "FLAG: column mismatch after field-name normalisation")

    return ComparisonReport(
        compare_date=compare_date,
        daily_rows=len(daily_on_day),
        historical_rows=len(hist_norm),
        matching_keys=len(shared),
        average_modal_diff=average_diff,
        unit_mismatch=unit_mismatch,
        column_mismatch=column_mismatch,
        notes=tuple(notes),
    )


def compare_normalized_sets(
    *,
    compare_date: dt.date,
    daily_records: Sequence[NormalizedPrice],
    historical_records: Sequence[NormalizedPrice],
    unit_issues: Sequence[str] = (),
    column_issue_notes: Sequence[str] = (),
) -> ComparisonReport:
    """Pure comparison used by tests (no HTTP)."""
    daily_on_day = [row for row in daily_records if row.date == compare_date]
    hist_on_day = [row for row in historical_records if row.date == compare_date]
    daily_map = {_match_key(row): row for row in daily_on_day}
    hist_map = {_match_key(row): row for row in hist_on_day}
    shared = set(daily_map) & set(hist_map)
    diffs: list[Decimal] = []
    for key in shared:
        left = daily_map[key].modal_price
        right = hist_map[key].modal_price
        if left is None or right is None:
            continue
        diffs.append(abs(left - right))
    notes = list(dict.fromkeys([*unit_issues, *column_issue_notes]))
    unit_mismatch = bool(unit_issues) or any(
        "price_unit is not rupees per quintal" in note for note in notes
    )
    column_mismatch = bool(column_issue_notes) or any(
        note.startswith("missing column") or "missing price" in note for note in notes
    )
    if unit_mismatch and not any(n.startswith("FLAG: unit") for n in notes):
        notes.insert(0, "FLAG: unit mismatch — prices must be rupees per quintal")
    if column_mismatch and not any(n.startswith("FLAG: column") for n in notes):
        notes.insert(0, "FLAG: column mismatch after field-name normalisation")
    return ComparisonReport(
        compare_date=compare_date,
        daily_rows=len(daily_on_day),
        historical_rows=len(hist_on_day),
        matching_keys=len(shared),
        average_modal_diff=float(sum(diffs) / len(diffs)) if diffs else None,
        unit_mismatch=unit_mismatch,
        column_mismatch=column_mismatch,
        notes=tuple(notes),
    )


def main(argv: list[str] | None = None) -> int:
    args = _parse_args([] if argv is None else argv)
    config_error = _missing_env_error()
    if config_error is not None:
        _print_summary({"message": config_error, "source": "agmarknet_historical", "status": "error"})
        return 1

    try:
        init_db()
        page_size = page_size_from_env()
        max_attempts = max_retries_from_env()
        historical = client_for_resource(HISTORICAL_RESOURCE_ID)
        daily = client_for_resource(CURRENT_DAILY_RESOURCE_ID)
    except AgmarknetError as exc:
        payload: dict[str, object] = {
            "message": str(exc),
            "source": "agmarknet_historical",
            "status": "error",
        }
        if exc.status_code is not None:
            payload["http_status"] = exc.status_code
        if exc.detail:
            payload["last_error"] = redact_sensitive(exc.detail)
        _print_summary(payload)
        return 1
    except Exception:
        _print_summary(
            {
                "message": "Could not connect to the database.",
                "source": "agmarknet_historical",
                "status": "error",
            }
        )
        return 1

    states = args.states if args.states is not None else states_from_env()
    try:
        with historical, daily:
            summary = run_backfill(
                historical_client=historical,
                daily_client=daily,
                session_factory=SessionLocal,
                start=args.start,
                end=args.end,
                states=states,
                commit=args.commit,
                page_size=page_size,
                max_attempts=max_attempts,
            )
    except Exception as exc:
        _print_summary(
            {
                "message": redact_sensitive(str(exc)) or "Backfill failed.",
                "source": "agmarknet_historical",
                "status": "error",
            }
        )
        return 1

    _print_summary(summary)
    _print_human_summary(summary)
    return 0 if summary.get("status") == "ok" else 1


def _fetch_day_state(
    client: PageClient,
    *,
    day: dt.date,
    state: str,
    page_size: int,
    max_attempts: int,
    request_pause: float,
    sleep: Callable[[float], None],
    rng: Callable[[], float],
) -> tuple[list[NormalizedPrice], int, int, int]:
    records: list[NormalizedPrice] = []
    rejected = 0
    pages = 0
    retries = 0
    offset = 0
    api_total: int | None = None
    previous_signature: tuple[tuple[object, ...], ...] | None = None

    while True:
        page, used = _fetch_page_with_retry(
            client,
            limit=page_size,
            offset=offset,
            state=state,
            on_date=day,
            max_attempts=max_attempts,
            sleep=sleep,
            rng=rng,
        )
        retries += used
        pages += 1
        if isinstance(page.total, int) and page.total > 0:
            api_total = page.total
        received_now = len(page.records) + page.rejected
        rejected += page.rejected
        if received_now == 0:
            break
        signature = tuple(
            (record.date, record.market, record.commodity, record.variety) for record in page.records
        )
        if signature and signature == previous_signature:
            _log(f"warning: pagination stalled on {day.isoformat()} state={state}")
            break
        previous_signature = signature
        records.extend(page.records)
        offset += received_now
        _log(
            f"  page {pages} fetched={received_now} day_total={len(records)} "
            f"rejected={rejected} state={state} date={day.isoformat()}"
        )
        if request_pause > 0:
            sleep(request_pause)
        if api_total is not None and offset >= api_total:
            break
        if len(page.records) + page.rejected < page_size:
            break
    return records, rejected, pages, retries


def _fetch_series_raw(
    client: PageClient,
    *,
    state: str,
    on_date: dt.date | None,
    page_size: int,
    max_attempts: int,
    request_pause: float,
    sleep: Callable[[float], None],
    rng: Callable[[], float],
    label: str,
) -> tuple[list[dict[str, Any]], list[NormalizedPrice], list[str]]:
    raw_rows: list[dict[str, Any]] = []
    normalized: list[NormalizedPrice] = []
    flags: list[str] = []
    offset = 0
    api_total: int | None = None
    page_number = 0

    while True:
        payload, used = _fetch_json_with_retry(
            client,
            limit=page_size,
            offset=offset,
            state=state,
            on_date=on_date,
            max_attempts=max_attempts,
            sleep=sleep,
            rng=rng,
        )
        del used
        page_number += 1
        records = payload.get("records")
        if not isinstance(records, list):
            raise AgmarknetError(f"{label} resource returned an invalid response")
        total = payload.get("total")
        if isinstance(total, int) and total > 0:
            api_total = total
        elif isinstance(total, str) and total.strip().isdigit():
            api_total = int(total.strip())
        if not records:
            break
        for item in records:
            if not isinstance(item, Mapping):
                flags.append(f"{label}: non-object row")
                continue
            raw = dict(item)
            raw_rows.append(raw)
            for issue in column_issues(raw):
                flags.append(f"{label}: {issue}")
            unit = price_unit_issue(raw)
            if unit:
                flags.append(f"{label}: {unit}")
            cleaned = normalize_record(raw)
            if cleaned is not None:
                normalized.append(cleaned)
        offset += len(records)
        _log(f"comparison {label}: page {page_number} rows={len(records)} running={len(raw_rows)}")
        if request_pause > 0:
            sleep(request_pause)
        if api_total is not None and offset >= api_total:
            break
        if len(records) < page_size:
            break
    return raw_rows, normalized, flags


def _fetch_page_with_retry(
    client: PageClient,
    *,
    limit: int,
    offset: int,
    state: str | None,
    on_date: dt.date | None,
    max_attempts: int,
    sleep: Callable[[float], None],
    rng: Callable[[], float],
) -> tuple[AgmarknetPage, int]:
    for attempt in range(1, max_attempts + 1):
        try:
            return (
                client.fetch_page(limit=limit, offset=offset, state=state, on_date=on_date),
                attempt - 1,
            )
        except AgmarknetError as exc:
            detail = _error_detail(exc)
            _log(f"warning: AGMARKNET attempt {attempt} failed: {detail}")
            if attempt == max_attempts or not _retryable(exc):
                exc.detail = detail
                raise
            sleep(_backoff_delay(attempt - 1, rng=rng))
    raise AgmarknetError(
        "AGMARKNET request failed",
        detail=format_request_error(exception_type="AgmarknetError"),
    )


def _fetch_json_with_retry(
    client: PageClient,
    *,
    limit: int,
    offset: int,
    state: str | None,
    on_date: dt.date | None,
    max_attempts: int,
    sleep: Callable[[float], None],
    rng: Callable[[], float],
) -> tuple[dict[str, Any], int]:
    for attempt in range(1, max_attempts + 1):
        try:
            return (
                client.fetch_json(limit=limit, offset=offset, state=state, on_date=on_date),
                attempt - 1,
            )
        except AgmarknetError as exc:
            detail = _error_detail(exc)
            _log(f"warning: AGMARKNET attempt {attempt} failed: {detail}")
            if attempt == max_attempts or not _retryable(exc):
                exc.detail = detail
                raise
            sleep(_backoff_delay(attempt - 1, rng=rng))
    raise AgmarknetError(
        "AGMARKNET request failed",
        detail=format_request_error(exception_type="AgmarknetError"),
    )


def _retryable(exc: AgmarknetError) -> bool:
    return exc.status_code in _RETRY_STATUSES or str(exc) in _RETRY_MESSAGES


def _backoff_delay(failed_attempt_index: int, *, rng: Callable[[], float] = random.random) -> float:
    base = min(2.0 * (2**failed_attempt_index), 30.0)
    return base * (0.5 + rng())


def _error_detail(exc: AgmarknetError) -> str:
    detail = getattr(exc, "detail", None)
    if isinstance(detail, str) and detail.strip():
        return redact_sensitive(detail)
    return format_request_error(
        exception_type=type(exc).__name__,
        status_code=exc.status_code,
    )


def _match_key(row: NormalizedPrice) -> tuple[str, str, str]:
    return (row.market, row.commodity, row.variety)


def _date_range(start: dt.date, end: dt.date) -> list[dt.date]:
    days: list[dt.date] = []
    cursor = start
    while cursor <= end:
        days.append(cursor)
        cursor += dt.timedelta(days=1)
    return days


def _comparison_dict(report: ComparisonReport) -> dict[str, object]:
    return {
        "average_modal_diff": report.average_modal_diff,
        "column_mismatch": report.column_mismatch,
        "compare_date": report.compare_date.isoformat(),
        "daily_rows": report.daily_rows,
        "historical_rows": report.historical_rows,
        "matching_keys": report.matching_keys,
        "notes": list(report.notes),
        "unit_mismatch": report.unit_mismatch,
    }


def _print_comparison(report: ComparisonReport) -> None:
    _log("--- resource comparison ---")
    _log(f"compare_date (latest daily covers): {report.compare_date.isoformat()}")
    _log(f"daily_rows: {report.daily_rows}")
    _log(f"historical_rows: {report.historical_rows}")
    _log(f"matching market+commodity+variety keys: {report.matching_keys}")
    if report.average_modal_diff is None:
        _log("average |modal_price| difference (matching keys): n/a")
    else:
        _log(f"average |modal_price| difference (matching keys): {report.average_modal_diff:.4f}")
    _log(f"unit_mismatch (must be Rs/quintal): {report.unit_mismatch}")
    _log(f"column_mismatch: {report.column_mismatch}")
    for note in report.notes:
        _log(f"note: {note}")
    _log("--- end comparison ---")


def _print_human_summary(summary: Mapping[str, object]) -> None:
    _log("--- backfill summary ---")
    _log(f"mode: {summary.get('mode')}")
    _log(f"date_range: {summary.get('date_start')} .. {summary.get('date_end')}")
    _log(f"rows_fetched (cleaned): {summary.get('fetched')}")
    label = "rows_inserted" if summary.get("commit") else "rows_would_insert"
    _log(f"{label}: {summary.get('inserted')}")
    _log(f"rows_skipped_duplicates: {summary.get('skipped_duplicates')}")
    _log(f"rows_rejected_bad: {summary.get('rejected')}")
    _log(f"status: {summary.get('status')}")
    _log("--- end summary ---")


def _print_summary(summary: dict[str, object]) -> None:
    print(json.dumps(summary, indent=2, sort_keys=True), flush=True)


def _log(line: str) -> None:
    print(redact_sensitive(line), flush=True)


def _missing_env_error() -> str | None:
    if not os.getenv("DATA_GOV_API_KEY", "").strip():
        return "Missing required environment variable: DATA_GOV_API_KEY."
    return None


def _parse_date_arg(value: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("dates must be YYYY-MM-DD") from exc


def _parse_states_arg(value: str) -> list[str]:
    parts = [part.strip() for part in value.split(",") if part.strip()]
    if not parts:
        raise argparse.ArgumentTypeError("provide at least one state")
    return parts


def _default_end() -> dt.date:
    return dt.date.today()


def _default_start() -> dt.date:
    return _default_end() - dt.timedelta(days=DEFAULT_LOOKBACK_DAYS)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Backfill AGMARKNET historical prices (dry-run unless --commit)."
    )
    parser.add_argument(
        "--start",
        type=_parse_date_arg,
        default=None,
        help=f"Inclusive start date YYYY-MM-DD (default: today-{DEFAULT_LOOKBACK_DAYS}).",
    )
    parser.add_argument(
        "--end",
        type=_parse_date_arg,
        default=None,
        help="Inclusive end date YYYY-MM-DD (default: today).",
    )
    parser.add_argument(
        "--states",
        type=_parse_states_arg,
        default=None,
        help="Comma-separated states (default: INGEST_STATES / Madhya Pradesh).",
    )
    parser.add_argument(
        "--commit",
        action="store_true",
        help="Write new rows. Without this flag the script only fetches and reports.",
    )
    args = parser.parse_args(argv)
    end = args.end if args.end is not None else _default_end()
    start = args.start if args.start is not None else end - dt.timedelta(days=DEFAULT_LOOKBACK_DAYS)
    if end < start:
        parser.error("--end must be on or after --start")
    args.start = start
    args.end = end
    return args


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
