"""Ingestion tests with a stubbed AGMARKNET client and a temporary database."""

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.db import Base, create_db_engine, normalize_database_url
from app.models import IngestRun, Price
from app.services.agmarknet import AgmarknetError, AgmarknetPage, NormalizedPrice
from scripts.ingest import (
    DEFAULT_PAGE_SIZE,
    MAX_ATTEMPTS,
    ensure_ingest_run_columns,
    github_actions_database_error,
    main,
    max_retries_from_env,
    page_size_from_env,
    run_ingestion,
    states_from_env,
)

_SUMMARY_KEYS = {
    "api_total",
    "complete",
    "data_date",
    "inserted",
    "pages",
    "received",
    "rejected",
    "retries",
    "source",
    "stalled",
    "status",
    "updated",
}

_WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "daily-ingest.yml"


def _price(**overrides: object) -> NormalizedPrice:
    values: dict[str, object] = {
        "date": dt.date(2024, 3, 20),
        "state": "Madhya Pradesh",
        "district": "Indore",
        "market": "Test Mandi",
        "commodity": "Test Wheat",
        "variety": "",
        "min_price": Decimal("10.00"),
        "max_price": Decimal("12.00"),
        "modal_price": Decimal("11.00"),
        "arrival_tonnes": None,
    }
    values.update(overrides)
    return NormalizedPrice(**values)


def _page(
    records: list[NormalizedPrice],
    *,
    total: int | None,
    offset: int,
    rejected: int = 0,
) -> AgmarknetPage:
    return AgmarknetPage(
        records=tuple(records),
        rejected=rejected,
        total=total,
        limit=1,
        offset=offset,
    )


class StubClient:
    def __init__(self, pages: list[AgmarknetPage], errors: list[Exception] | None = None) -> None:
        self.pages = list(pages)
        self.errors = list(errors or [])
        self.calls: list[dict[str, object]] = []

    def __enter__(self) -> "StubClient":
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def fetch_page(
        self,
        *,
        limit: int,
        offset: int,
        state: str | None = None,
    ) -> AgmarknetPage:
        self.calls.append({"limit": limit, "offset": offset, "state": state})
        if self.errors:
            raise self.errors.pop(0)
        return self.pages.pop(0)


def _factory(session: Session) -> sessionmaker[Session]:
    bind = session.get_bind()
    return sessionmaker(bind=bind, autoflush=False)


def test_ingestion_pages_until_the_reported_total(session: Session) -> None:
    client = StubClient(
        [
            _page([_price(market="Test A")], total=2, offset=0),
            _page([_price(market="Test B", modal_price=None)], total=2, offset=1),
        ]
    )
    summary = run_ingestion(
        client=client,
        session_factory=_factory(session),
        page_size=1,
        sleep=lambda _delay: None,
    )

    assert summary["status"] == "ok"
    assert summary["source"] == "agmarknet"
    assert summary["complete"] is True
    assert summary["pages"] == 2
    assert summary["inserted"] == 2
    assert summary["api_total"] == 2
    assert summary["data_date"] == "2024-03-20"
    assert [call["offset"] for call in client.calls] == [0, 1]
    with _factory(session)() as db:
        stored = db.scalars(select(Price).order_by(Price.market)).all()
    assert [row.market for row in stored] == ["Test A", "Test B"]
    assert stored[1].modal_price is None
    with _factory(session)() as db:
        recorded = db.scalars(select(IngestRun)).one()
    assert recorded.status == "ok"
    assert recorded.received == 2
    assert recorded.inserted == 2
    assert recorded.message is None
    assert set(summary) == _SUMMARY_KEYS


def test_duplicate_page_keeps_existing_price_when_the_new_value_is_missing(session: Session) -> None:
    original = _price(market="Test A", min_price=Decimal("10.00"), modal_price=Decimal("11.00"))
    repeat = _price(market="Test A", min_price=None, modal_price=Decimal("19.00"))
    extra = _price(market="Test B", min_price=Decimal("5.00"), modal_price=Decimal("6.00"))
    client = StubClient(
        [
            _page([original], total=None, offset=0),
            _page([repeat, extra], total=None, offset=1),
            _page([], total=None, offset=3),
        ]
    )
    summary = run_ingestion(
        client=client,
        session_factory=_factory(session),
        page_size=1,
        sleep=lambda _delay: None,
    )

    assert summary["inserted"] == 2
    assert summary["updated"] == 1
    assert summary["complete"] is False
    assert summary["status"] == "ok_unverified"
    assert summary["api_total"] is None
    with _factory(session)() as db:
        saved = db.scalars(select(Price).where(Price.market == "Test A")).one()
    assert saved.min_price == Decimal("10.00")
    assert saved.modal_price == Decimal("19.00")


def test_empty_page_before_a_positive_total_is_retried(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delays: list[float] = []
    printed: list[tuple[tuple[object, ...], dict[str, object]]] = []
    times = iter((0.0, 2.5, 4.0))

    def capture_print(*args: object, **kwargs: object) -> None:
        printed.append((args, dict(kwargs)))

    monkeypatch.setattr("builtins.print", capture_print)
    client = StubClient(
        [
            _page([_price(market="Test A")], total=2, offset=0),
            _page([], total=2, offset=1),
            _page([_price(market="Test B")], total=2, offset=1),
        ]
    )
    summary = run_ingestion(
        client=client,
        session_factory=_factory(session),
        page_size=1,
        sleep=delays.append,
        clock=lambda: next(times),
        rng=lambda: 0.5,
    )

    assert summary["status"] == "ok"
    assert summary["complete"] is True
    assert summary["inserted"] == 2
    assert summary["retries"] == 1
    assert "message" not in summary
    assert set(summary) == _SUMMARY_KEYS
    assert delays == [2.0]
    assert [call["offset"] for call in client.calls] == [0, 1, 1]
    assert [args[0] for args, _kwargs in printed] == [
        "page 1 fetched 1 running 1 elapsed 2.5s",
        "warning: empty page 2, 1 rows still missing",
        "page 2 fetched 1 running 2 elapsed 4.0s",
    ]
    assert all(kwargs.get("flush") is True for _args, kwargs in printed)
    with _factory(session)() as db:
        recorded = db.scalars(select(IngestRun)).one()
    assert recorded.status == "ok"
    assert recorded.retries == 1
    assert recorded.message == "recovered after empty page 2, 1 rows still missing"


def test_zero_total_keeps_paging_until_an_empty_page(session: Session) -> None:
    client = StubClient(
        [
            _page([_price(market="Test A")], total=0, offset=0),
            _page([_price(market="Test B")], total=0, offset=1),
            _page([], total=0, offset=2),
        ]
    )
    summary = run_ingestion(
        client=client,
        session_factory=_factory(session),
        page_size=10,
        sleep=lambda _delay: None,
    )

    assert summary["api_total"] is None
    assert summary["complete"] is False
    assert summary["status"] == "ok_unverified"
    assert summary["pages"] == 3
    assert summary["inserted"] == 2
    assert [call["offset"] for call in client.calls] == [0, 1, 2]


def test_short_page_does_not_end_an_unknown_total(session: Session) -> None:
    client = StubClient(
        [
            _page([_price(market="Test A"), _price(market="Test B")], total=None, offset=0),
            _page([_price(market="Test C")], total=None, offset=2),
            _page([], total=None, offset=3),
        ]
    )
    summary = run_ingestion(
        client=client,
        session_factory=_factory(session),
        page_size=10,
        sleep=lambda _delay: None,
    )

    assert summary["received"] == 3
    assert summary["pages"] == 3
    assert summary["status"] == "ok_unverified"


def test_unknown_total_below_recent_days_is_partial(session: Session) -> None:
    with _factory(session)() as db:
        for days_ago in range(1, 8):
            db.add(
                IngestRun(
                    run_time=dt.datetime(2024, 3, 1, tzinfo=dt.timezone.utc),
                    data_date=dt.date(2024, 3, 20) - dt.timedelta(days=days_ago),
                    received=1000,
                    inserted=1000,
                    updated=0,
                    rejected=0,
                    retries=0,
                    pages=1,
                    status="ok",
                )
            )
        db.commit()
    client = StubClient(
        [
            _page([_price()], total=0, offset=0),
            _page([], total=0, offset=1),
        ]
    )
    summary = run_ingestion(
        client=client,
        session_factory=_factory(session),
        page_size=10,
        sleep=lambda _delay: None,
    )

    assert summary["status"] == "partial"
    assert summary["complete"] is False
    assert "Warning:" in str(summary["message"])
    assert summary["received"] == 1
    with _factory(session)() as db:
        recorded = db.scalars(select(IngestRun).order_by(IngestRun.id.desc())).first()
    assert recorded is not None
    assert recorded.status == "partial"
    assert recorded.message == summary["message"]


def test_retry_after_502_then_store(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delays: list[float] = []
    printed: list[str] = []

    def capture_print(*args: object, **_kwargs: object) -> None:
        printed.append(str(args[0]) if args else "")

    monkeypatch.setattr("builtins.print", capture_print)
    client = StubClient(
        pages=[_page([_price()], total=1, offset=0)],
        errors=[
            AgmarknetError(
                "AGMARKNET is unavailable (HTTP 502)",
                status_code=502,
                detail="exception_type=HTTPStatusError; http_status=502; body=<html>bad</html>",
            )
        ],
    )
    summary = run_ingestion(
        client=client,
        session_factory=_factory(session),
        page_size=10,
        sleep=delays.append,
        max_attempts=3,
        rng=lambda: 0.5,
    )

    assert summary["status"] == "ok"
    assert summary["retries"] == 1
    assert "last_error" not in summary
    assert delays == [2.0]
    assert summary["inserted"] == 1
    assert len(client.calls) == 2
    assert any(
        line.startswith("warning: AGMARKNET attempt 1 failed:") and "http_status=502" in line
        for line in printed
    )


def test_timeout_retries_use_five_attempts_and_exponential_backoff(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delays: list[float] = []
    printed: list[str] = []

    def capture_print(*args: object, **_kwargs: object) -> None:
        printed.append(str(args[0]) if args else "")

    monkeypatch.setattr("builtins.print", capture_print)
    client = StubClient(
        pages=[],
        errors=[
            AgmarknetError(
                "AGMARKNET request timed out",
                detail="exception_type=ReadTimeout",
            )
            for _ in range(MAX_ATTEMPTS)
        ],
    )
    summary = run_ingestion(
        client=client,
        session_factory=_factory(session),
        sleep=delays.append,
        rng=lambda: 0.5,
    )

    assert summary["status"] == "error"
    assert summary["complete"] is False
    assert summary["message"] == "AGMARKNET request timed out"
    assert summary["last_error"] == "exception_type=ReadTimeout"
    assert summary["pages"] == 0
    assert summary["received"] == 0
    assert summary["retries"] == MAX_ATTEMPTS - 1
    assert len(client.calls) == MAX_ATTEMPTS
    assert delays == [2.0, 4.0, 8.0, 16.0]
    assert "api-key" not in json.dumps(summary)
    assert len([line for line in printed if "AGMARKNET attempt" in line and "failed" in line]) == (
        MAX_ATTEMPTS
    )


def test_default_page_size_timeout_and_states(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGMARKNET_PAGE_SIZE", raising=False)
    monkeypatch.delenv("AGMARKNET_MAX_RETRIES", raising=False)
    monkeypatch.delenv("INGEST_STATES", raising=False)
    assert DEFAULT_PAGE_SIZE == 200
    assert page_size_from_env() == 200
    assert max_retries_from_env() == 5
    assert MAX_ATTEMPTS == 5
    assert states_from_env() == ["Madhya Pradesh"]
    monkeypatch.setenv("INGEST_STATES", "Madhya Pradesh, Rajasthan")
    assert states_from_env() == ["Madhya Pradesh", "Rajasthan"]


def test_unauthorized_response_is_not_retried(session: Session) -> None:
    client = StubClient(
        pages=[],
        errors=[
            AgmarknetError(
                "AGMARKNET rejected the API key (HTTP 401)",
                status_code=401,
                detail="exception_type=HTTPStatusError; http_status=401; body=unauthorized",
            )
        ],
    )
    summary = run_ingestion(
        client=client,
        session_factory=_factory(session),
        sleep=lambda _delay: (_ for _ in ()).throw(AssertionError("should not sleep")),
    )

    assert summary["status"] == "error"
    assert summary["http_status"] == 401
    assert summary["last_error"] == (
        "exception_type=HTTPStatusError; http_status=401; body=unauthorized"
    )
    assert summary["inserted"] == 0
    assert summary["retries"] == 0
    assert len(client.calls) == 1
    assert "api-key" not in json.dumps(summary)


def test_repeated_page_stops_without_inventing_rows(session: Session) -> None:
    repeated = _page([_price()], total=50, offset=0)
    client = StubClient([repeated, repeated])
    summary = run_ingestion(
        client=client,
        session_factory=_factory(session),
        page_size=1,
        sleep=lambda _delay: None,
    )

    assert summary["stalled"] is True
    assert summary["complete"] is False
    assert summary["inserted"] == 1
    assert summary["pages"] == 2
    with _factory(session)() as db:
        assert db.scalars(select(Price)).one().commodity == "Test Wheat"


def _load_summary(output: str) -> dict[str, object]:
    start = output.rfind("\n{")
    payload = output[start + 1 :] if start != -1 else output
    loaded = json.loads(payload)
    assert isinstance(loaded, dict)
    return loaded


def _run_main(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    session: Session,
    client: StubClient,
    argv: list[str] | None = None,
) -> tuple[int, dict[str, object], str]:
    monkeypatch.setattr("scripts.ingest.init_db", lambda: None)
    monkeypatch.setattr("scripts.ingest.page_size_from_env", lambda: 1)
    monkeypatch.setattr("scripts.ingest.max_retries_from_env", lambda: MAX_ATTEMPTS)
    monkeypatch.setattr("scripts.ingest.AgmarknetClient.from_settings", lambda: client)
    monkeypatch.setattr("scripts.ingest.SessionLocal", _factory(session))
    monkeypatch.setattr("scripts.ingest.time.sleep", lambda _delay: None)
    monkeypatch.setattr("scripts.ingest.random.random", lambda: 0.5)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    args = [] if argv is None else list(argv)
    if "--all-states" not in args:
        args.append("--all-states")
    code = main(args)
    output = capsys.readouterr().out
    return code, _load_summary(output), output


def test_stalled_pagination_exits_nonzero(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repeated = _page([_price()], total=50, offset=0)
    code, summary, _output = _run_main(monkeypatch, capsys, session, StubClient([repeated, repeated]))

    assert code == 1
    assert summary["status"] == "error"
    assert summary["stalled"] is True
    assert summary["complete"] is False
    assert summary["inserted"] == 1
    assert summary["pages"] == 2
    with _factory(session)() as db:
        assert db.scalars(select(Price)).one().commodity == "Test Wheat"


def test_maximum_page_exhaustion_is_partial_and_exits_zero(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pages = [
        _page([_price(market="Test A")], total=10, offset=0),
        _page([_price(market="Test B")], total=10, offset=1),
    ]
    code, summary, output = _run_main(
        monkeypatch,
        capsys,
        session,
        StubClient(pages),
        ["--max-pages", "2", "--all-states"],
    )

    assert code == 0
    assert summary["status"] == "partial"
    assert summary["stalled"] is False
    assert summary["complete"] is False
    assert summary["pages"] == 2
    assert summary["inserted"] == 2
    assert summary["api_total"] == 10
    assert summary["message"] == "Pagination stopped after the maximum number of pages."
    assert "page 1 fetched 1 running 1 elapsed " in output
    assert "page 2 fetched 1 running 2 elapsed " in output
    assert "page 3 " not in output
    with _factory(session)() as db:
        stored = db.scalars(select(Price).order_by(Price.market)).all()
    assert [row.market for row in stored] == ["Test A", "Test B"]


def test_empty_page_before_reported_total_is_incomplete(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = StubClient(
        [
            _page([_price(market="Test A")], total=4, offset=0),
            _page([], total=4, offset=1),
            _page([], total=4, offset=1),
            _page([], total=4, offset=1),
            _page([], total=4, offset=1),
            _page([], total=4, offset=1),
        ]
    )
    code, summary, output = _run_main(monkeypatch, capsys, session, client)

    assert code == 1
    assert summary["status"] == "error"
    assert summary["complete"] is False
    assert summary["stalled"] is False
    assert summary["inserted"] == 1
    assert summary["api_total"] == 4
    assert summary["retries"] == MAX_ATTEMPTS - 1
    assert summary["message"] == "Pagination stopped on an empty page before the reported total."
    assert set(summary) == _SUMMARY_KEYS | {"message"}
    warning = "warning: empty page 2, 3 rows still missing"
    assert output.count(warning) == MAX_ATTEMPTS
    assert "page 1 fetched 1 running 1 elapsed " in output
    assert "page 2 fetched 0 running 1 elapsed " in output
    with _factory(session)() as db:
        assert db.scalars(select(Price)).one().market == "Test A"
        recorded = db.scalars(select(IngestRun)).one()
    assert recorded.status == "error"
    assert recorded.retries == MAX_ATTEMPTS - 1
    assert recorded.message == "empty page 2, 3 rows still missing"


def test_finished_pagination_exits_zero(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    reached_total = StubClient([_page([_price(market="Test A")], total=1, offset=0)])
    code, summary, _output = _run_main(monkeypatch, capsys, session, reached_total)
    assert code == 0
    assert summary["complete"] is True
    assert summary["inserted"] == 1
    assert set(summary) == _SUMMARY_KEYS

    no_total = StubClient(
        [
            _page([_price(market="Test B")], total=None, offset=0),
            _page([], total=None, offset=1),
        ]
    )
    code, summary, _output = _run_main(monkeypatch, capsys, session, no_total)
    assert code == 0
    assert summary["status"] == "ok_unverified"
    assert summary["complete"] is False
    assert summary["api_total"] is None
    with _factory(session)() as db:
        stored = db.scalars(select(Price).order_by(Price.market)).all()
    assert [row.market for row in stored] == ["Test A", "Test B"]


def test_postgres_url_normalization_and_sqlite_default() -> None:
    sqlite_url = "sqlite:///tmp/mandimitra.db"
    assert normalize_database_url(sqlite_url) == sqlite_url

    remote = normalize_database_url("postgresql://user:secret@ep.example.neon.tech:5432/neondb")
    assert remote.startswith("postgresql+psycopg://")
    assert "sslmode=require" in remote
    assert remote.count("sslmode") == 1

    postgres_scheme = normalize_database_url("postgres://user:secret@db.example.com/neondb")
    assert postgres_scheme.startswith("postgresql+psycopg://")
    assert "sslmode=require" in postgres_scheme

    local = normalize_database_url("postgresql://user:secret@localhost:5432/mandimitra")
    assert local.startswith("postgresql+psycopg://")
    assert "sslmode" not in local

    existing = normalize_database_url(
        "postgresql://user:secret@ep.example.neon.tech/neondb?sslmode=require"
    )
    assert existing.count("sslmode") == 1

    engine = create_db_engine("postgresql://user:secret@ep.example.neon.tech/neondb")
    try:
        visible = str(engine.url)
        assert "secret" not in visible
        assert engine.url.drivername == "postgresql+psycopg"
        assert engine.url.query["sslmode"] == "require"
    finally:
        engine.dispose()


def test_github_actions_refuses_sqlite(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("DATABASE_URL", raising=False)

    def fail_if_called() -> None:
        raise AssertionError("database setup should not run")

    monkeypatch.setattr("scripts.ingest.init_db", fail_if_called)
    assert github_actions_database_error() == "GitHub Actions requires DATABASE_URL to be a hosted PostgreSQL URL."
    assert main() == 1
    output = capsys.readouterr().out
    assert "hosted PostgreSQL" in output
    assert "api-key" not in output


def test_database_failure_does_not_print_the_url(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def explode() -> None:
        raise OperationalError("connect", {}, Exception("postgresql://user:supersecret@db.example.com/neondb"))

    monkeypatch.setattr("scripts.ingest.init_db", explode)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert main() == 1
    output = capsys.readouterr().out
    assert "Could not connect to the database." in output
    assert "supersecret" not in output
    assert "db.example.com" not in output


def test_each_page_prints_a_flushed_progress_line(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    printed: list[tuple[tuple[object, ...], dict[str, object]]] = []
    times = iter((10.0, 12.4, 15.0))

    def capture_print(*args: object, **kwargs: object) -> None:
        printed.append((args, dict(kwargs)))

    monkeypatch.setattr("builtins.print", capture_print)
    summary = run_ingestion(
        client=StubClient(
            [
                _page([_price(market="Test A")], total=2, offset=0),
                _page([_price(market="Test B")], total=2, offset=1),
            ]
        ),
        session_factory=_factory(session),
        page_size=1,
        sleep=lambda _delay: None,
        clock=lambda: next(times),
    )

    assert [args[0] for args, _kwargs in printed] == [
        "page 1 fetched 1 running 1 elapsed 2.4s",
        "page 2 fetched 1 running 2 elapsed 5.0s",
    ]
    assert all(kwargs.get("flush") is True for _args, kwargs in printed)
    assert summary["status"] == "ok"
    assert summary["complete"] is True
    assert set(summary) == _SUMMARY_KEYS


def test_max_pages_option_rejects_zero() -> None:
    with pytest.raises(SystemExit) as caught:
        main(["--max-pages", "0"])
    assert caught.value.code == 2


def test_state_filter_fetches_one_series_per_state(session: Session) -> None:
    client = StubClient(
        [
            _page([_price(market="Indore", state="Madhya Pradesh")], total=1, offset=0),
            _page([_price(market="Jaipur", state="Rajasthan")], total=1, offset=0),
        ]
    )
    summary = run_ingestion(
        client=client,
        session_factory=_factory(session),
        page_size=1,
        sleep=lambda _delay: None,
        states=["Madhya Pradesh", "Rajasthan"],
        rng=lambda: 0.5,
    )

    assert summary["status"] == "ok"
    assert summary["complete"] is True
    assert summary["inserted"] == 2
    assert summary["api_total"] == 2
    assert [call["state"] for call in client.calls] == ["Madhya Pradesh", "Rajasthan"]
    assert [call["offset"] for call in client.calls] == [0, 0]


def test_all_states_flag_skips_state_filter(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("INGEST_STATES", "Madhya Pradesh")
    code, summary, _output = _run_main(
        monkeypatch,
        capsys,
        session,
        StubClient([_page([_price(market="Test A")], total=1, offset=0)]),
        ["--all-states"],
    )
    assert code == 0
    assert summary["status"] == "ok"
    assert summary["complete"] is True


def test_empty_page_outcome_is_stored_when_the_message_column_is_missing(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    Base.metadata.create_all(bind=engine)
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE ingest_runs DROP COLUMN message"))
    factory = sessionmaker(bind=engine, autoflush=False)
    summary = run_ingestion(
        client=StubClient(
            [
                _page([_price(market="Test A")], total=4, offset=0),
                _page([], total=4, offset=1),
            ]
        ),
        session_factory=factory,
        page_size=1,
        sleep=lambda _delay: None,
        max_attempts=1,
    )

    assert summary["status"] == "error"
    assert summary["message"] == "Pagination stopped on an empty page before the reported total."
    assert set(summary) == _SUMMARY_KEYS | {"message"}
    with factory() as db:
        recorded = db.scalars(select(IngestRun)).one()
    assert recorded.message == "empty page 2, 3 rows still missing"
    assert "message" in {column["name"] for column in inspect(engine).get_columns("ingest_runs")}
    ensure_ingest_run_columns(engine)
    engine.dispose()


def test_workflow_is_scheduled_and_uses_repository_secrets() -> None:
    text = _WORKFLOW.read_text()
    assert 'cron: "30 13 * * *"' in text
    assert "workflow_dispatch" in text
    assert 'python-version: "3.11"' in text
    assert "cache: pip" in text
    assert "backend/requirements.txt" in text
    assert "python backend/scripts/ingest.py" in text
    assert "secrets.DATA_GOV_API_KEY" in text
    assert "secrets.AGMARKNET_RESOURCE_ID" in text
    assert "secrets.DATABASE_URL" in text
    assert text.count("timeout-minutes: 60") >= 1
    assert "timeout-minutes: 90" not in text
    assert "contents: read" in text
    assert "cancel-in-progress: false" in text
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("DATA_GOV_API_KEY:") or stripped.startswith("DATABASE_URL:"):
            assert "${{ secrets." in stripped
            assert "http" not in stripped
