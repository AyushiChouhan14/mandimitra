"""Page through AGMARKNET and upsert stored prices.

The script writes only rows returned by the API. It does not fill missing
prices. Run it from ``backend`` so ``app`` can be imported:

    python scripts/ingest.py
"""

from __future__ import annotations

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

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.db import SessionLocal, init_db
from app.services.agmarknet import (
    AgmarknetClient,
    AgmarknetError,
    AgmarknetPage,
    store_records,
)

DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
MAX_PAGES = 5000
MAX_ATTEMPTS = 4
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
    sleep: Callable[[float], None] = time.sleep,
    max_attempts: int = MAX_ATTEMPTS,
) -> dict[str, object]:
    """Fetch pages and upsert them. Earlier pages stay stored if a later page fails."""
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
    stop_reason = "capped"

    for _page_number in range(MAX_PAGES):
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
            return _fail(summary, str(exc), exc.status_code)
        summary["retries"] = int(summary["retries"]) + retries
        summary["pages"] = int(summary["pages"]) + 1
        if page.total is not None:
            summary["api_total"] = page.total

        received_now = len(page.records) + page.rejected
        summary["received"] = int(summary["received"]) + received_now
        summary["rejected"] = int(summary["rejected"]) + page.rejected
        if received_now == 0:
            # An empty page finishes a run only when the API gave no total, or
            # the rows already stored have reached that total. Earlier commits
            # stay in place.
            reported_total = summary["api_total"]
            if isinstance(reported_total, int) and offset < reported_total:
                stop_reason = "short"
            elif isinstance(reported_total, int):
                stop_reason = "total"
            else:
                stop_reason = "empty"
            break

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
        if page.total is not None and offset >= page.total:
            stop_reason = "total"
            break
    else:
        stop_reason = "capped"

    summary["complete"] = stop_reason in {"empty", "total"}
    if stop_reason == "stalled":
        summary["message"] = "Pagination stalled on a repeated page."
    elif stop_reason == "capped":
        summary["message"] = "Pagination stopped after the maximum number of pages."
    elif stop_reason == "short":
        summary["message"] = "Pagination stopped on an empty page before the reported total."
    if seen_dates:
        summary["data_date"] = max(seen_dates).isoformat()
    return summary


def main() -> int:
    """Print a JSON summary. Exit 1 unless the run finished the available pages."""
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

    try:
        with client:
            summary = run_ingestion(
                client=client,
                session_factory=SessionLocal,
                page_size=page_size,
            )
    except Exception:
        _print_summary({"message": "Ingestion failed.", "source": "agmarknet", "status": "error"})
        return 1
    _print_summary(summary)
    if summary.get("status") == "ok" and summary.get("complete") is True:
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
            if attempt == max_attempts or not _retryable(exc):
                exc._attempts = attempt - 1  # noqa: SLF001
                raise
            sleep(delay)
            delay = min(delay * 2, 30.0)
    raise AgmarknetError("AGMARKNET request failed")


def _retryable(exc: AgmarknetError) -> bool:
    return exc.status_code in _RETRY_STATUSES or str(exc) in _RETRY_MESSAGES


def _attempts_used(exc: AgmarknetError) -> int:
    attempts = getattr(exc, "_attempts", None)
    if isinstance(attempts, int):
        return attempts
    return 0


def _fail(summary: dict[str, object], message: str, status_code: int | None) -> dict[str, object]:
    summary["status"] = "error"
    summary["complete"] = False
    summary["message"] = message
    if status_code is not None:
        summary["http_status"] = status_code
    return summary


def _print_summary(summary: dict[str, object]) -> None:
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
