"""SQLAlchemy engine and session for the API database."""

from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings, sample_database_url

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class Base(DeclarativeBase):
    pass


def is_live_database_url(database_url: str) -> bool:
    """True when the URL is hosted Postgres or any non-sample SQLite file."""
    raw = database_url.strip()
    if not raw:
        return False
    scheme = raw.split(":", 1)[0].lower()
    if scheme.startswith("postgres"):
        return True
    if scheme.startswith("sqlite"):
        return "sample.db" not in raw
    return True


def normalize_database_url(database_url: str) -> str:
    """Return a SQLAlchemy URL. SQLite is unchanged. PostgreSQL uses psycopg.

    Remote PostgreSQL hosts get ``sslmode=require`` when the URL does not
    already choose an SSL mode. The password is preserved for the driver and
    is not written to logs by this function.
    """
    raw = database_url.strip()
    if not raw:
        raise RuntimeError("DATABASE_URL is empty.")
    if raw.split(":", 1)[0].lower().startswith("sqlite"):
        return raw

    url = make_url(raw)
    if url.drivername in {"postgres", "postgresql", "postgresql+psycopg2"}:
        url = url.set(drivername="postgresql+psycopg")
    host = (url.host or "").strip().lower()
    query = dict(url.query)
    if host not in _LOCAL_HOSTS and not any(key.lower() == "sslmode" for key in query):
        query["sslmode"] = "require"
        url = url.set(query=query)
    return url.render_as_string(hide_password=False)


def create_db_engine(database_url: str) -> Engine:
    url = normalize_database_url(database_url)
    if url.split(":", 1)[0].lower().startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    return create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"prepare_threshold": None},
    )


def _boot_database_url() -> str:
    settings = get_settings()
    if settings.sample_mode:
        configured = settings.database_url.strip()
        if configured and is_live_database_url(configured):
            raise RuntimeError(
                "SAMPLE_MODE=true refuses a live DATABASE_URL. "
                "Unset DATABASE_URL (or disable SAMPLE_MODE) so the API can use "
                f"{sample_database_url()}."
            )
        return sample_database_url()
    return settings.resolved_database_url()


engine = create_db_engine(_boot_database_url())
SessionLocal = sessionmaker(bind=engine, autoflush=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Create missing tables (prices, mandis, ingest_runs, ingest_state_days, …).

    Safe to call on every API/cron start. Uses ``create_all`` so new models such
    as ``IngestStateDay`` appear automatically on first boot against Neon.
    """
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    _ensure_prices_is_sample_column()
    _ensure_alerts_owner_token_column()


def _ensure_alerts_owner_token_column() -> None:
    """Add alerts.owner_token (+ index) on DBs created before device-scoped alerts.

    Additive only: existing rows keep their data with ``owner_token`` NULL.
    Never drops or recreates the alerts table.
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if "alerts" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("alerts")}
    dialect = engine.dialect.name
    with engine.begin() as connection:
        if "owner_token" not in columns:
            # Nullable so legacy Almond / pre-auth rows remain valid untouched.
            if dialect == "sqlite":
                connection.execute(
                    text("ALTER TABLE alerts ADD COLUMN owner_token VARCHAR(128)")
                )
            else:
                connection.execute(
                    text(
                        "ALTER TABLE alerts ADD COLUMN IF NOT EXISTS "
                        "owner_token VARCHAR(128)"
                    )
                )
        # Index may be missing even when the column was added manually.
        connection.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_alerts_owner_token "
                "ON alerts (owner_token)"
            )
        )


def _ensure_prices_is_sample_column() -> None:
    """Add prices.is_sample on older databases created before the column existed."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if "prices" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("prices")}
    if "is_sample" in columns:
        return
    dialect = engine.dialect.name
    with engine.begin() as connection:
        if dialect == "sqlite":
            connection.execute(
                text("ALTER TABLE prices ADD COLUMN is_sample BOOLEAN NOT NULL DEFAULT 0")
            )
        else:
            connection.execute(
                text(
                    "ALTER TABLE prices ADD COLUMN IF NOT EXISTS "
                    "is_sample BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
