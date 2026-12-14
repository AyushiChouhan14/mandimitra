"""Page through AGMARKNET and upsert stored prices.

The script writes only rows returned by the API. It does not fill missing
prices. Run it from ``backend`` so ``app`` can be imported:

    python scripts/ingest.py
    python scripts/ingest.py --max-pages 2

Progress lines are printed before the JSON summary. ``--max-pages`` stops
after that many stored pages for a short test run.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from collections.abc import Callable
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

DEFAULT_PAGE_SIZE = 1000
MAX_PAGE_SIZE = 1000
MAX_PAGES = 5000
MAX_ATTEMPTS = 5
_RETRY_STATUSES = {429, 500, 502, 503}
_RETRY_MESSAGES = {"AGMARKNET request timed out", "AGMARKNET request failed"}


class PageClient(Protocol):
    def fetch_page(self, *, limit: int, offset: int) -> AgmarknetPage:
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
    offset = 0
    previous_signature: tuple[tuple[object, ...], ...] | None = None
    seen_dates: list[object] = []
    empty_tries = 0
    empty_outcome: str | None = None
    stop_reason = "capped"
    started = clock()
    next_page = 1
    completed_pages = 0

    while completed_pages < max_pages:
        try:
            page, retries = _fetch_with_retry(
                client,
                limit=page_size,
                offset=offset,
                sleep=sleep,
                max_attempts=max_attempts,
            )
        except AgmarknetError as exc:
            summary["retries"] = int(summary["retries"]) + _attempts_used(exc)
            return _record_run(
                session_factory,
                _fail(summary, str(exc), exc.status_code, last_error=_error_detail(exc)),
                empty_outcome=empty_outcome,
            )
        summary["retries"] = int(summary["retries"]) + retries
        summary["pages"] = int(summary["pages"]) + 1
        # A missing total, or a reported total of 0, is not a real count.
        if isinstance(page.total, int) and page.total > 0:
            summary["api_total"] = page.total

        received_now = len(page.records) + page.rejected
        summary["received"] = int(summary["received"]) + received_now
        summary["rejected"] = int(summary["rejected"]) + page.rejected
        if received_now == 0:
            # Keep earlier commits. One empty response is not the end while a
            # positive total still says rows remain; data.gov.in sometimes
            # returns an empty page in the middle of a snapshot.
            reported_total = summary["api_total"]
            still_expected = (
                isinstance(reported_total, int) and reported_total > 0 and offset < reported_total
            )
            empty_tries += 1
            if still_expected:
                missing = int(reported_total) - offset
                _log_empty_page(next_page, missing)
                empty_outcome = f"empty page {next_page}, {missing} rows still missing"
            if still_expected and empty_tries < max_attempts:
                summary["retries"] = int(summary["retries"]) + 1
                sleep(min(2.0 * (2 ** (empty_tries - 1)), 30.0))
                continue
            empty_tries = 0
            if still_expected:
                stop_reason = "short"
            elif isinstance(reported_total, int) and reported_total > 0:
                stop_reason = "total"
            else:
                stop_reason = "unknown"
            _log_progress(next_page, 0, int(summary["received"]), clock() - started)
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
            return _fail(summary, "Could not write prices to the database.", None)
        summary["inserted"] = int(summary["inserted"]) + counts.inserted
        summary["updated"] = int(summary["updated"]) + counts.updated
        summary["rejected"] = int(summary["rejected"]) + counts.rejected
        seen_dates.extend(record.date for record in page.records)
        offset += received_now
        _log_progress(next_page, received_now, int(summary["received"]), clock() - started)
        next_page += 1
        completed_pages += 1
        reported_total = summary["api_total"]
        if isinstance(reported_total, int) and reported_total > 0 and offset >= reported_total:
            stop_reason = "total"
            break
    else:
        stop_reason = "capped"

    if seen_dates:
        summary["data_date"] = max(seen_dates).isoformat()
    summary["complete"] = stop_reason == "total"
    if stop_reason == "stalled":
        summary["status"] = "error"
        summary["message"] = "Pagination stalled on a repeated page."
    elif stop_reason == "capped":
        summary["status"] = "error"
        summary["message"] = "Pagination stopped after the maximum number of pages."
    elif stop_reason == "short":
        summary["status"] = "error"
        summary["message"] = "Pagination stopped on an empty page before the reported total."
    elif stop_reason == "unknown":
        _mark_unknown_total(summary, session_factory)
    return _record_run(session_factory, summary, empty_outcome=empty_outcome)


def main(argv: list[str] | None = None) -> int:
    """Print a JSON summary. Exit 1 unless the run finished the available pages."""
    args = _parse_args([] if argv is None else argv)
    hosted_error = github_actions_database_error()
    if hosted_error is not None:
        _print_summary({"message": hosted_error, "source": "agmarknet", "status": "error"})
        return 1
    try:
        init_db()
        page_size = page_size_from_env()
        client = AgmarknetClient.from_settings()
    except AgmarknetError as exc:
        payload: dict[str, object] = {"message": str(exc), "source": "agmarknet", "status": "error"}
        if exc.status_code is not None:
            payload["http_status"] = exc.status_code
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
    try:
        with client:
            summary = run_ingestion(
                client=client,
                session_factory=SessionLocal,
                page_size=page_size,
                max_pages=page_limit,
            )
    except Exception:
        _print_summary({"message": "Ingestion failed.", "source": "agmarknet", "status": "error"})
        return 1
    _print_summary(summary)
    if summary.get("status") in {"ok", "ok_unverified"}:
        return 0
    return 1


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


def _log_progress(page_number: int, fetched: int, running: int, elapsed: float) -> None:
    _log_line(f"page {page_number} fetched {fetched} running {running} elapsed {elapsed:.1f}s")


def _log_empty_page(page_number: int, missing: int) -> None:
    _log_line(f"warning: empty page {page_number}, {missing} rows still missing")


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


def _fetch_with_retry(
    client: PageClient,
    *,
    limit: int,
    offset: int,
    sleep: Callable[[float], None],
    max_attempts: int,
) -> tuple[AgmarknetPage, int]:
    delay = 2.0
    for attempt in range(1, max_attempts + 1):
        try:
            return client.fetch_page(limit=limit, offset=offset), attempt - 1
        except AgmarknetError as exc:
            detail = _error_detail(exc)
            _log_line(f"warning: AGMARKNET attempt {attempt} failed: {detail}")
            if attempt == max_attempts or not _retryable(exc):
                exc._attempts = attempt - 1  # noqa: SLF001
                exc.detail = detail
                raise
            sleep(delay)
            delay = min(delay * 2, 30.0)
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
        if summary.get("status") in {"ok", "ok_unverified"}:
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
