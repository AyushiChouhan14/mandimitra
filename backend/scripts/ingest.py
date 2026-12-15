"""Page through AGMARKNET and upsert stored prices.

The script writes only rows returned by the API. It does not fill missing
prices. Run it from ``backend`` so ``app`` can be imported:

    python scripts/ingest.py
    python scripts/ingest.py --max-pages 2
    python scripts/ingest.py --all-states

By default only ``INGEST_STATES`` (Madhya Pradesh) are fetched. Progress lines
are printed before the JSON summary. ``--max-pages`` stops early with status
``partial`` and exit code 0.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import func, inspect, select, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.db import SessionLocal, init_db
from app.models import IngestRun
from app.services.agmarknet import (
    AgmarknetClient,
    AgmarknetError,
    AgmarknetPage,
    format_request_error,
    redact_sensitive,
    store_records,
)

DEFAULT_PAGE_SIZE = 200
MAX_PAGE_SIZE = 1000
MAX_PAGES = 5000
DEFAULT_MAX_RETRIES = 5
MAX_ATTEMPTS = DEFAULT_MAX_RETRIES
DEFAULT_INGEST_STATES = ("Madhya Pradesh",)
_RETRY_STATUSES = {429, 500, 502, 503}
_RETRY_MESSAGES = {"AGMARKNET request timed out", "AGMARKNET request failed"}
_SUCCESS_STATUSES = {"ok", "ok_unverified", "partial"}


class PageClient(Protocol):
    def fetch_page(
        self,
        *,
        limit: int,
        offset: int,
        state: str | None = None,
    ) -> AgmarknetPage:
        """Return one validated AGMARKNET page."""


def run_ingestion(
    *,
    client: PageClient,
    session_factory: sessionmaker[Session],
    page_size: int = DEFAULT_PAGE_SIZE,
    sleep: Callable[[float], None] | None = None,
    max_attempts: int = MAX_ATTEMPTS,
    max_pages: int = MAX_PAGES,
    clock: Callable[[], float] = time.monotonic,
    states: Sequence[str] | None = None,
    rng: Callable[[], float] = random.random,
) -> dict[str, object]:
    """Fetch pages and upsert them. Earlier pages stay stored if a later page fails."""
    if sleep is None:
        sleep = time.sleep
    if max_pages < 1:
        raise ValueError("max_pages must be at least 1.")
    summary: dict[str, object] = {
        "api_total": None,
        "complete": False,
        "data_date": None,
        "inserted": 0,
        "pages": 0,
        "received": 0,
        "rejected": 0,
        "retries": 0,
        "source": "agmarknet",
        "stalled": False,
        "status": "ok",
        "updated": 0,
    }
    intentional_page_cap = max_pages < MAX_PAGES
    series: list[str | None] = [None] if states is None else list(states)
    if not series:
        series = [None]
    seen_dates: list[object] = []
    empty_outcome: str | None = None
    stop_reason = "capped"
    started = clock()
    pages_left = max_pages

    for state in series:
        if pages_left < 1:
            stop_reason = "capped"
            break
        try:
            stop_reason, empty_outcome = _ingest_state_series(
                client=client,
                session_factory=session_factory,
                summary=summary,
                page_size=page_size,
                sleep=sleep,
                max_attempts=max_attempts,
                max_pages=pages_left,
                clock=clock,
                started=started,
                seen_dates=seen_dates,
                state=state,
                rng=rng,
                empty_outcome=empty_outcome,
            )
        except AgmarknetError:
            if seen_dates:
                summary["data_date"] = max(seen_dates).isoformat()
            return _record_run(session_factory, summary, empty_outcome=empty_outcome)
        pages_left = max_pages - int(summary["pages"])
        if stop_reason in {"stalled", "short", "capped", "db_error"}:
            break

    if seen_dates:
        summary["data_date"] = max(seen_dates).isoformat()
    summary["complete"] = stop_reason == "total"

    if summary.get("status") == "error":
        return _record_run(session_factory, summary, empty_outcome=empty_outcome)
    if stop_reason == "stalled":
        summary["status"] = "error"
        summary["message"] = "Pagination stalled on a repeated page."
    elif stop_reason == "capped":
        summary["status"] = "partial" if intentional_page_cap else "error"
        summary["message"] = "Pagination stopped after the maximum number of pages."
    elif stop_reason == "short":
        summary["status"] = "error"
        summary["message"] = "Pagination stopped on an empty page before the reported total."
    elif stop_reason == "unknown":
        _mark_unknown_total(summary, session_factory)
    return _record_run(session_factory, summary, empty_outcome=empty_outcome)


def _ingest_state_series(
    *,
    client: PageClient,
    session_factory: sessionmaker[Session],
    summary: dict[str, object],
    page_size: int,
    sleep: Callable[[float], None],
    max_attempts: int,
    max_pages: int,
    clock: Callable[[], float],
    started: float,
    seen_dates: list[object],
    state: str | None,
    rng: Callable[[], float],
    empty_outcome: str | None,
) -> tuple[str, str | None]:
    """Page one filtered (or unfiltered) series. Returns (stop_reason, empty_outcome)."""
    offset = 0
    previous_signature: tuple[tuple[object, ...], ...] | None = None
    empty_tries = 0
    stop_reason = "capped"
    next_page = int(summary["pages"]) + 1
    completed_pages = 0
    series_api_total: int | None = None
    state_total_recorded = False

    while completed_pages < max_pages:
        try:
            page, retries = _fetch_with_retry(
                client,
                limit=page_size,
                offset=offset,
                state=state,
                sleep=sleep,
                max_attempts=max_attempts,
                rng=rng,
            )
        except AgmarknetError as exc:
            summary["retries"] = int(summary["retries"]) + _attempts_used(exc)
            _fail(summary, str(exc), exc.status_code, last_error=_error_detail(exc))
            raise
        summary["retries"] = int(summary["retries"]) + retries
        summary["pages"] = int(summary["pages"]) + 1
        if isinstance(page.total, int) and page.total > 0:
            series_api_total = page.total
            if not state_total_recorded:
                current = summary["api_total"]
                summary["api_total"] = (int(current) if isinstance(current, int) else 0) + page.total
                state_total_recorded = True

        received_now = len(page.records) + page.rejected
        summary["received"] = int(summary["received"]) + received_now
        summary["rejected"] = int(summary["rejected"]) + page.rejected
        if received_now == 0:
            still_expected = (
                isinstance(series_api_total, int)
                and series_api_total > 0
                and offset < series_api_total
            )
            empty_tries += 1
            if still_expected:
                missing = int(series_api_total) - offset
                _log_empty_page(next_page, missing, state=state)
                empty_outcome = f"empty page {next_page}, {missing} rows still missing"
            if still_expected and empty_tries < max_attempts:
                summary["retries"] = int(summary["retries"]) + 1
                sleep(_backoff_delay(empty_tries - 1, rng=rng))
                continue
            empty_tries = 0
            if still_expected:
                stop_reason = "short"
            elif isinstance(series_api_total, int) and series_api_total > 0:
                stop_reason = "total"
            else:
                stop_reason = "unknown"
            _log_progress(
                next_page,
                0,
                int(summary["received"]),
                clock() - started,
                state=state,
            )
            completed_pages += 1
            break
        empty_tries = 0

        signature = tuple(
            (record.date, record.market, record.commodity, record.variety) for record in page.records
        )
        if signature and signature == previous_signature:
            summary["stalled"] = True
            stop_reason = "stalled"
            summary["received"] = int(summary["received"]) - received_now
            summary["rejected"] = int(summary["rejected"]) - page.rejected
            break
        previous_signature = signature

        try:
            with session_factory() as session:
                counts = store_records(session, page.records)
        except SQLAlchemyError:
            _fail(summary, "Could not write prices to the database.", None)
            return "db_error", empty_outcome
        summary["inserted"] = int(summary["inserted"]) + counts.inserted
        summary["updated"] = int(summary["updated"]) + counts.updated
        summary["rejected"] = int(summary["rejected"]) + counts.rejected
        seen_dates.extend(record.date for record in page.records)
        offset += received_now
        _log_progress(
            next_page,
            received_now,
            int(summary["received"]),
            clock() - started,
            state=state,
        )
        next_page += 1
        completed_pages += 1
        if isinstance(series_api_total, int) and offset >= series_api_total:
            stop_reason = "total"
            break
    else:
        stop_reason = "capped"

    return stop_reason, empty_outcome


def main(argv: list[str] | None = None) -> int:
    """Print a JSON summary. Exit 1 only for real failures."""
    args = _parse_args([] if argv is None else argv)
    hosted_error = github_actions_database_error()
    if hosted_error is not None:
        _print_summary({"message": hosted_error, "source": "agmarknet", "status": "error"})
        return 1
    try:
        init_db()
        page_size = page_size_from_env()
        max_attempts = max_retries_from_env()
        client = AgmarknetClient.from_settings()
    except AgmarknetError as exc:
        payload: dict[str, object] = {"message": str(exc), "source": "agmarknet", "status": "error"}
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
                "source": "agmarknet",
                "status": "error",
            }
        )
        return 1

    page_limit = MAX_PAGES if args.max_pages is None else args.max_pages
    states = None if args.all_states else states_from_env()
    try:
        with client:
            summary = run_ingestion(
                client=client,
                session_factory=SessionLocal,
                page_size=page_size,
                max_pages=page_limit,
                max_attempts=max_attempts,
                states=states,
            )
    except Exception:
        _print_summary({"message": "Ingestion failed.", "source": "agmarknet", "status": "error"})
        return 1
    _print_summary(summary)
    if summary.get("status") in _SUCCESS_STATUSES:
        _check_alerts_after_ingest()
        return 0
    return 1


def _check_alerts_after_ingest() -> int:
    """After new prices are saved, mark any crossed active alerts as triggered.

    Human-readable progress goes to stderr so stdout stays a single JSON object
    for scripts/tests that parse the summary.
    """
    try:
        from app.services.alerts import check_alerts
    except Exception as exc:  # noqa: BLE001
        print(f"alerts: could not load checker ({exc})", file=sys.stderr, flush=True)
        return 0
    try:
        with SessionLocal() as session:
            triggered = check_alerts(session)
        print(f"alerts: triggered {triggered}", file=sys.stderr, flush=True)
        return int(triggered)
    except Exception as exc:  # noqa: BLE001
        print(f"alerts: check failed ({exc})", file=sys.stderr, flush=True)
        return 0


def github_actions_database_error() -> str | None:
    """Refuse a disposable SQLite file when the job runs on a GitHub-hosted runner."""
    if os.getenv("GITHUB_ACTIONS") != "true":
        return None
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url or database_url.split(":", 1)[0].lower().startswith("sqlite"):
        return "GitHub Actions requires DATABASE_URL to be a hosted PostgreSQL URL."
    return None


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Ingest AGMARKNET prices.")
    parser.add_argument(
        "--max-pages",
        type=_max_pages_arg,
        default=None,
        help=f"Stop after this many pages (1 to {MAX_PAGES}). For a short test run.",
    )
    parser.add_argument(
        "--all-states",
        action="store_true",
        help="Fetch every state. Ignores INGEST_STATES.",
    )
    return parser.parse_args(argv)


def _max_pages_arg(value: str) -> int:
    if not value.isdigit():
        raise argparse.ArgumentTypeError("max-pages must be an integer of at least 1.")
    parsed = int(value)
    if parsed < 1 or parsed > MAX_PAGES:
        raise argparse.ArgumentTypeError(f"max-pages must be an integer from 1 to {MAX_PAGES}.")
    return parsed


def _log_line(line: str) -> None:
    print(line, flush=True)


def _log_progress(
    page_number: int,
    fetched: int,
    running: int,
    elapsed: float,
    *,
    state: str | None = None,
) -> None:
    suffix = f" state={state}" if state else ""
    _log_line(
        f"page {page_number} fetched {fetched} running {running} elapsed {elapsed:.1f}s{suffix}"
    )


def _log_empty_page(page_number: int, missing: int, *, state: str | None = None) -> None:
    suffix = f" state={state}" if state else ""
    _log_line(f"warning: empty page {page_number}, {missing} rows still missing{suffix}")


def ensure_ingest_run_columns(bind: Engine) -> None:
    """Add outcome storage when ingest_runs was created before that column existed."""
    inspector = inspect(bind)
    if not inspector.has_table("ingest_runs"):
        return
    names = {column["name"] for column in inspector.get_columns("ingest_runs")}
    if "message" in names:
        return
    with bind.begin() as connection:
        connection.execute(text("ALTER TABLE ingest_runs ADD COLUMN message VARCHAR(512)"))


def page_size_from_env() -> int:
    raw = os.getenv("AGMARKNET_PAGE_SIZE", "").strip()
    if not raw:
        return DEFAULT_PAGE_SIZE
    if not raw.isdigit():
        raise AgmarknetError("AGMARKNET_PAGE_SIZE must be an integer from 1 to 1000.")
    size = int(raw)
    if not 1 <= size <= MAX_PAGE_SIZE:
        raise AgmarknetError("AGMARKNET_PAGE_SIZE must be an integer from 1 to 1000.")
    return size


def max_retries_from_env() -> int:
    raw = os.getenv("AGMARKNET_MAX_RETRIES", "").strip()
    if not raw:
        return DEFAULT_MAX_RETRIES
    if not raw.isdigit():
        raise AgmarknetError("AGMARKNET_MAX_RETRIES must be an integer of at least 1.")
    value = int(raw)
    if value < 1:
        raise AgmarknetError("AGMARKNET_MAX_RETRIES must be an integer of at least 1.")
    return value


def states_from_env() -> list[str]:
    raw = os.getenv("INGEST_STATES")
    if raw is None:
        return list(DEFAULT_INGEST_STATES)
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    return parts or list(DEFAULT_INGEST_STATES)


def _backoff_delay(failed_attempt_index: int, *, rng: Callable[[], float] = random.random) -> float:
    """Exponential backoff with jitter. Index 0 → about 2s when rng returns 0.5."""
    base = min(2.0 * (2**failed_attempt_index), 30.0)
    return base * (0.5 + rng())


def _fetch_with_retry(
    client: PageClient,
    *,
    limit: int,
    offset: int,
    state: str | None,
    sleep: Callable[[float], None],
    max_attempts: int,
    rng: Callable[[], float],
) -> tuple[AgmarknetPage, int]:
    for attempt in range(1, max_attempts + 1):
        try:
            return (
                client.fetch_page(limit=limit, offset=offset, state=state),
                attempt - 1,
            )
        except AgmarknetError as exc:
            detail = _error_detail(exc)
            _log_line(f"warning: AGMARKNET attempt {attempt} failed: {detail}")
            if attempt == max_attempts or not _retryable(exc):
                exc._attempts = attempt - 1  # noqa: SLF001
                exc.detail = detail
                raise
            sleep(_backoff_delay(attempt - 1, rng=rng))
    raise AgmarknetError(
        "AGMARKNET request failed",
        detail=format_request_error(exception_type="AgmarknetError"),
    )


def _retryable(exc: AgmarknetError) -> bool:
    return exc.status_code in _RETRY_STATUSES or str(exc) in _RETRY_MESSAGES


def _attempts_used(exc: AgmarknetError) -> int:
    attempts = getattr(exc, "_attempts", None)
    if isinstance(attempts, int):
        return attempts
    return 0


def _error_detail(exc: AgmarknetError) -> str:
    """Secret-safe diagnostic for attempt logs and the JSON ``last_error`` field."""
    detail = getattr(exc, "detail", None)
    if isinstance(detail, str) and detail.strip():
        return redact_sensitive(detail)
    return format_request_error(
        exception_type=type(exc).__name__,
        status_code=exc.status_code,
    )


def _mark_unknown_total(summary: dict[str, object], session_factory: sessionmaker[Session]) -> None:
    """A total of 0 or no total is unknown. Compare this run with recent days."""
    summary["complete"] = False
    data_date = _summary_date(summary.get("data_date"))
    history = _recent_day_counts(session_factory, before=data_date)
    received = int(summary["received"])
    if not history:
        summary["status"] = "ok_unverified"
        summary["message"] = (
            "The API total was unknown and there is no earlier ingest history to compare."
        )
        return
    average = sum(history) / len(history)
    if received < 0.7 * average:
        summary["status"] = "partial"
        summary["message"] = (
            "Warning: today's row count is below 70% of the average of the last "
            f"{len(history)} stored days, and the API total was unknown."
        )
        return
    summary["status"] = "ok"


def _recent_day_counts(
    session_factory: sessionmaker[Session],
    *,
    before: dt.date | None,
) -> list[int]:
    if before is None:
        return []
    with session_factory() as session:
        rows = session.execute(
            select(func.max(IngestRun.received))
            .where(IngestRun.data_date.is_not(None))
            .where(IngestRun.data_date < before)
            .group_by(IngestRun.data_date)
            .order_by(IngestRun.data_date.desc())
            .limit(7)
        ).scalars()
        return [int(count) for count in rows if count is not None]


def _record_run(
    session_factory: sessionmaker[Session],
    summary: dict[str, object],
    *,
    empty_outcome: str | None = None,
) -> dict[str, object]:
    try:
        ensure_ingest_run_columns(_engine_from_factory(session_factory))
        with session_factory() as session:
            session.add(
                IngestRun(
                    run_time=dt.datetime.now(dt.timezone.utc),
                    data_date=_summary_date(summary.get("data_date")),
                    received=int(summary["received"]),
                    inserted=int(summary["inserted"]),
                    updated=int(summary["updated"]),
                    rejected=int(summary["rejected"]),
                    retries=int(summary["retries"]),
                    pages=int(summary["pages"]),
                    status=str(summary["status"]),
                    message=_message_for_record(summary, empty_outcome),
                )
            )
            session.commit()
    except SQLAlchemyError:
        if summary.get("status") in _SUCCESS_STATUSES:
            summary["status"] = "error"
            summary["complete"] = False
            summary["message"] = "Could not record the ingest run."
    return summary


def _engine_from_factory(session_factory: sessionmaker[Session]) -> Engine:
    session = session_factory()
    try:
        bind = session.get_bind()
    finally:
        session.close()
    if isinstance(bind, Connection):
        return bind.engine
    return bind


def _message_for_record(summary: dict[str, object], empty_outcome: str | None) -> str | None:
    """Keep the JSON summary as it is. Store the empty-page outcome on the row."""
    if (
        empty_outcome
        and summary.get("message") == "Pagination stopped on an empty page before the reported total."
    ):
        text_value = empty_outcome
    elif empty_outcome and "message" not in summary:
        text_value = f"recovered after {empty_outcome}"
    else:
        message = summary.get("message")
        text_value = message if isinstance(message, str) else ""
    if not text_value:
        return None
    return text_value[:512]


def _summary_date(value: object) -> dt.date | None:
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        return dt.date.fromisoformat(value)
    return None


def _fail(
    summary: dict[str, object],
    message: str,
    status_code: int | None,
    *,
    last_error: str | None = None,
) -> dict[str, object]:
    summary["status"] = "error"
    summary["complete"] = False
    summary["message"] = message
    if status_code is not None:
        summary["http_status"] = status_code
    if last_error:
        summary["last_error"] = redact_sensitive(last_error)
    return summary


def _print_summary(summary: dict[str, object]) -> None:
    print(json.dumps(summary, indent=2, sort_keys=True), flush=True)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
