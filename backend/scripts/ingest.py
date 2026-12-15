"""Page through AGMARKNET and upsert stored prices.

Fetches **all** pages for each configured state (no shared page budget). One
failed state does not block the rest. Timeouts/504s retry the same offset
(resume the failed page); a later run can resume via ``ingest_state_days.next_offset``.
Per (date, state) rows are marked ``complete`` or ``partial``.

The script writes only rows returned by the API. It does not fill missing
prices. Run it from ``backend`` so ``app`` can be imported:

    python scripts/ingest.py
    python scripts/ingest.py --max-pages 2
    python scripts/ingest.py --all-states

By default only ``INGEST_STATES`` (Madhya Pradesh) are fetched. Progress lines
are printed before the JSON summary. ``--max-pages`` is for short tests only
(status ``partial``, exit 0). Full runs omit ``--max-pages``.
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
from app.models import IngestRun, IngestStateDay
from app.services.agmarknet import (
    AgmarknetClient,
    AgmarknetError,
    AgmarknetPage,
    format_request_error,
    redact_sensitive,
    store_records,
)
from app.services.ingest_coverage import COMPLETE, PARTIAL

DEFAULT_PAGE_SIZE = 200
MAX_PAGE_SIZE = 1000
# Hard ceiling only for --max-pages validation. Full runs use max_pages=None (no cap).
MAX_PAGES = 100_000
DEFAULT_MAX_RETRIES = 5
MAX_ATTEMPTS = DEFAULT_MAX_RETRIES
DEFAULT_INGEST_STATES = ("Madhya Pradesh",)
_RETRY_STATUSES = {429, 500, 502, 503, 504}
_RETRY_MESSAGES = {"AGMARKNET request timed out", "AGMARKNET request failed"}
_SUCCESS_STATUSES = {"ok", "ok_unverified", "partial"}
_RESUME_LOOKBACK_DAYS = 2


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
    max_pages: int | None = None,
    clock: Callable[[], float] = time.monotonic,
    states: Sequence[str] | None = None,
    rng: Callable[[], float] = random.random,
) -> dict[str, object]:
    """Fetch all pages per configured state. One slow/failed state does not block others.

    ``max_pages`` is None for a full run (no page cap). Pass an integer only for
    intentional short tests (``--max-pages``). Retries keep the same offset so a
    timeout resumes the failed page; a later run can resume via ``next_offset``.
    """
    if sleep is None:
        sleep = time.sleep
    if max_pages is not None and max_pages < 1:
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
        "states": [],
        "status": "ok",
        "updated": 0,
    }
    intentional_page_cap = max_pages is not None
    series: list[str | None] = [None] if states is None else list(states)
    if not series:
        series = [None]
    seen_dates: list[dt.date] = []
    empty_outcome: str | None = None
    state_results: list[dict[str, object]] = []
    started = clock()

    for state in series:
        state_label = state if state is not None else "(all)"
        _log_line(f"state start {state_label}")
        resume_offset = _resume_offset(session_factory, state)
        if resume_offset > 0:
            _log_line(f"state resume {state_label} offset={resume_offset}")
        result, empty_outcome = _ingest_state_series(
            client=client,
            session_factory=session_factory,
            summary=summary,
            page_size=page_size,
            sleep=sleep,
            max_attempts=max_attempts,
            max_pages=max_pages,
            clock=clock,
            started=started,
            seen_dates=seen_dates,
            state=state,
            rng=rng,
            empty_outcome=empty_outcome,
            start_offset=resume_offset,
        )
        state_results.append(result)
        _record_state_days(session_factory, result)
        _log_line(
            f"state done {state_label} pages={result['pages']} "
            f"rows={result['rows_fetched']} status={result['status']}"
        )

    summary["states"] = state_results
    if seen_dates:
        summary["data_date"] = max(seen_dates).isoformat()
    _apply_run_status(
        summary,
        state_results=state_results,
        intentional_page_cap=intentional_page_cap,
        session_factory=session_factory,
    )
    return _record_run(session_factory, summary, empty_outcome=empty_outcome)


def _ingest_state_series(
    *,
    client: PageClient,
    session_factory: sessionmaker[Session],
    summary: dict[str, object],
    page_size: int,
    sleep: Callable[[float], None],
    max_attempts: int,
    max_pages: int | None,
    clock: Callable[[], float],
    started: float,
    seen_dates: list[dt.date],
    state: str | None,
    rng: Callable[[], float],
    empty_outcome: str | None,
    start_offset: int = 0,
) -> tuple[dict[str, object], str | None]:
    """Page one state (or unfiltered series). Never raises — returns a state result."""
    state_label = state if state is not None else "(all)"
    offset = max(0, start_offset)
    previous_signature: tuple[tuple[object, ...], ...] | None = None
    empty_tries = 0
    stop_reason = "capped"
    state_pages = 0
    state_rows = 0
    state_dates: list[dt.date] = []
    seen_states: set[str] = set()
    series_api_total: int | None = None
    state_total_recorded = False
    message: str | None = None

    while max_pages is None or state_pages < max_pages:
        next_page = int(summary["pages"]) + 1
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
            detail = _error_detail(exc)
            if exc.status_code is not None:
                summary["http_status"] = exc.status_code
            summary["last_error"] = detail
            message = str(exc)
            stop_reason = "api_error"
            break
        summary["retries"] = int(summary["retries"]) + retries
        summary["pages"] = int(summary["pages"]) + 1
        state_pages += 1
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
                # Same offset — resume the failed/empty page after backoff.
                summary["pages"] = int(summary["pages"]) - 1
                state_pages -= 1
                summary["retries"] = int(summary["retries"]) + 1
                sleep(_backoff_delay(empty_tries - 1, rng=rng))
                continue
            empty_tries = 0
            if still_expected:
                stop_reason = "short"
                message = "Pagination stopped on an empty page before the reported total."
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
            break
        empty_tries = 0

        signature = tuple(
            (record.date, record.market, record.commodity, record.variety) for record in page.records
        )
        if signature and signature == previous_signature:
            summary["stalled"] = True
            stop_reason = "stalled"
            message = "Pagination stalled on a repeated page."
            summary["received"] = int(summary["received"]) - received_now
            summary["rejected"] = int(summary["rejected"]) - page.rejected
            break
        previous_signature = signature

        try:
            with session_factory() as session:
                counts = store_records(session, page.records)
        except SQLAlchemyError:
            stop_reason = "db_error"
            message = "Could not write prices to the database."
            break
        summary["inserted"] = int(summary["inserted"]) + counts.inserted
        summary["updated"] = int(summary["updated"]) + counts.updated
        summary["rejected"] = int(summary["rejected"]) + counts.rejected
        state_rows += received_now
        for record in page.records:
            seen_dates.append(record.date)
            state_dates.append(record.date)
            if record.state:
                seen_states.add(record.state)
        offset += received_now
        _log_progress(
            next_page,
            received_now,
            int(summary["received"]),
            clock() - started,
            state=state,
        )
        if isinstance(series_api_total, int) and offset >= series_api_total:
            stop_reason = "total"
            break
    else:
        stop_reason = "capped"
        message = "Pagination stopped after the maximum number of pages."

    if stop_reason == "total":
        finished = True
        status = COMPLETE
    elif stop_reason == "unknown":
        finished = True
        status = COMPLETE
    else:
        finished = False
        status = PARTIAL
    if isinstance(state, str) and state.strip():
        seen_states.add(state.strip())
    result: dict[str, object] = {
        "state": state_label,
        "pages": state_pages,
        "rows_fetched": state_rows,
        "finished": finished,
        "status": status,
        "stop_reason": stop_reason,
        "data_dates": sorted({day.isoformat() for day in state_dates}),
        "seen_states": sorted(seen_states),
        "next_offset": offset,
        "message": message,
        "filter_state": state,
    }
    return result, empty_outcome


def _apply_run_status(
    summary: dict[str, object],
    *,
    state_results: list[dict[str, object]],
    intentional_page_cap: bool,
    session_factory: sessionmaker[Session],
) -> None:
    """Set overall summary status from per-state outcomes."""
    if not state_results:
        summary["complete"] = False
        summary["status"] = "error"
        summary["message"] = "No states were ingested."
        return

    stop_reasons = [str(item["stop_reason"]) for item in state_results]
    finished_flags = [bool(item["finished"]) for item in state_results]
    rows_flags = [int(item["rows_fetched"]) > 0 for item in state_results]
    any_complete_state = any(str(item["status"]) == COMPLETE for item in state_results)
    all_finished = all(finished_flags)
    summary["complete"] = all_finished and all(
        str(item["stop_reason"]) in {"total", "unknown"} for item in state_results
    )

    if all(reason == "total" for reason in stop_reasons):
        summary["status"] = "ok"
        summary.pop("message", None)
        return
    if all_finished and all(reason in {"total", "unknown"} for reason in stop_reasons):
        if any(reason == "unknown" for reason in stop_reasons):
            _mark_unknown_total(summary, session_factory)
        else:
            summary["status"] = "ok"
            summary.pop("message", None)
        return

    if any_complete_state and any(not flag for flag in finished_flags):
        summary["status"] = "partial"
        summary["complete"] = False
        summary["message"] = "One or more states are incomplete; others finished."
        if any(reason == "stalled" for reason in stop_reasons):
            summary["stalled"] = True
        return

    if any(reason == "db_error" for reason in stop_reasons) and not any(rows_flags):
        summary["status"] = "error"
        summary["message"] = "Could not write prices to the database."
        return
    if any(reason == "api_error" for reason in stop_reasons) and not any(rows_flags):
        message = next(
            (
                str(item["message"])
                for item in state_results
                if item.get("message") and str(item["stop_reason"]) == "api_error"
            ),
            "AGMARKNET request failed",
        )
        _fail(
            summary,
            message,
            summary.get("http_status") if isinstance(summary.get("http_status"), int) else None,
            last_error=summary.get("last_error")
            if isinstance(summary.get("last_error"), str)
            else None,
        )
        return
    if any(reason == "stalled" for reason in stop_reasons):
        summary["status"] = "error"
        summary["stalled"] = True
        summary["message"] = "Pagination stalled on a repeated page."
        return
    if any(reason == "short" for reason in stop_reasons):
        summary["status"] = "error"
        summary["message"] = "Pagination stopped on an empty page before the reported total."
        return
    if any(reason == "capped" for reason in stop_reasons):
        summary["status"] = "partial" if intentional_page_cap else "error"
        summary["message"] = "Pagination stopped after the maximum number of pages."
        return
    if any(reason == "api_error" for reason in stop_reasons):
        summary["status"] = "partial"
        summary["message"] = "One or more states failed after retries; others may be complete."
        return
    summary["status"] = "partial"
    summary["message"] = "Ingest finished with incomplete state coverage."


def _resume_offset(session_factory: sessionmaker[Session], state: str | None) -> int:
    """Resume a recent partial state from its stored next_offset."""
    if not state:
        return 0
    cutoff = dt.date.today() - dt.timedelta(days=_RESUME_LOOKBACK_DAYS)
    try:
        with session_factory() as session:
            row = session.scalar(
                select(IngestStateDay)
                .where(
                    IngestStateDay.state == state,
                    IngestStateDay.status == PARTIAL,
                    IngestStateDay.data_date >= cutoff,
                    IngestStateDay.next_offset > 0,
                )
                .order_by(IngestStateDay.data_date.desc(), IngestStateDay.updated_at.desc())
            )
    except SQLAlchemyError:
        return 0
    if row is None:
        return 0
    return int(row.next_offset)


def _record_state_days(
    session_factory: sessionmaker[Session],
    result: dict[str, object],
) -> None:
    """Upsert complete/partial status for each (date, state) touched by this series."""
    data_dates_raw = result.get("data_dates")
    dates: list[dt.date] = []
    if isinstance(data_dates_raw, list):
        for item in data_dates_raw:
            if isinstance(item, str):
                try:
                    dates.append(dt.date.fromisoformat(item))
                except ValueError:
                    continue
    if not dates:
        return

    seen_raw = result.get("seen_states")
    target_states: list[str] = []
    if isinstance(seen_raw, list):
        target_states = [str(name).strip() for name in seen_raw if str(name).strip()]
    filter_state = result.get("filter_state")
    if not target_states and isinstance(filter_state, str) and filter_state.strip():
        target_states = [filter_state.strip()]
    if not target_states:
        return

    try:
        with session_factory() as session:
            now = dt.datetime.now(dt.timezone.utc)
            status = str(result["status"])
            pages = int(result["pages"])
            rows_fetched = int(result["rows_fetched"])
            next_offset = int(result["next_offset"])
            message = result.get("message")
            message_text = message if isinstance(message, str) else None
            for data_date in dates:
                for state_name in target_states:
                    existing = session.scalar(
                        select(IngestStateDay).where(
                            IngestStateDay.data_date == data_date,
                            IngestStateDay.state == state_name,
                        )
                    )
                    if existing is None:
                        session.add(
                            IngestStateDay(
                                data_date=data_date,
                                state=state_name,
                                pages=pages,
                                rows_fetched=rows_fetched,
                                status=status,
                                next_offset=next_offset if status == PARTIAL else 0,
                                updated_at=now,
                                message=(message_text[:512] if message_text else None),
                            )
                        )
                        continue
                    # Never downgrade a completed (date, state) to partial.
                    if existing.status == COMPLETE and status == PARTIAL:
                        continue
                    existing.pages = pages
                    existing.rows_fetched = rows_fetched
                    existing.status = status
                    existing.next_offset = next_offset if status == PARTIAL else 0
                    existing.updated_at = now
                    existing.message = message_text[:512] if message_text else None
            session.commit()
    except SQLAlchemyError:
        _log_line("warning: could not record ingest_state_days")


def main(argv: list[str] | None = None) -> int:
    """Print a JSON summary. Exit 1 only for real failures."""
    args = _parse_args([] if argv is None else argv)

    # Fail fast with a clear, secret-safe message (variable names only — never values).
    config_error = missing_required_env_error() or github_actions_database_error()
    if config_error is not None:
        _print_summary({"message": config_error, "source": "agmarknet", "status": "error"})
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

    # None = fetch every page for each state (no shared page budget).
    page_limit = args.max_pages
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


def missing_required_env_error() -> str | None:
    """Return a secret-safe message listing required env vars that are unset/empty."""
    missing: list[str] = []
    if not os.getenv("DATA_GOV_API_KEY", "").strip():
        missing.append("DATA_GOV_API_KEY")
    if not os.getenv("AGMARKNET_RESOURCE_ID", "").strip():
        missing.append("AGMARKNET_RESOURCE_ID")
    if not missing:
        return None
    if len(missing) == 1:
        return f"Missing required environment variable: {missing[0]}."
    return f"Missing required environment variables: {', '.join(missing)}."


def github_actions_database_error() -> str | None:
    """Refuse a disposable SQLite file when the job runs on a GitHub-hosted runner."""
    if os.getenv("GITHUB_ACTIONS") != "true":
        return None
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        return (
            "Missing required environment variable: DATABASE_URL. "
            "GitHub Actions needs a hosted PostgreSQL URL (for example Neon or Supabase). "
            "A local SQLite file on the runner is deleted when the job ends."
        )
    if database_url.split(":", 1)[0].lower().startswith("sqlite"):
        return (
            "DATABASE_URL points at SQLite. "
            "GitHub Actions needs a hosted PostgreSQL URL so ingested prices survive between runs."
        )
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
