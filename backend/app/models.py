"""Market price and mandi tables."""

import datetime as dt
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, Date, DateTime, Float, Index, Integer, JSON, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Price(Base):
    __tablename__ = "prices"
    __table_args__ = (
        UniqueConstraint(
            "date",
            "market",
            "commodity",
            "variety",
            name="uq_prices_date_market_commodity_variety",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[dt.date] = mapped_column(Date, nullable=False)
    state: Mapped[str] = mapped_column(String(255), nullable=False)
    district: Mapped[str] = mapped_column(String(255), nullable=False)
    market: Mapped[str] = mapped_column(String(255), nullable=False)
    commodity: Mapped[str] = mapped_column(String(255), nullable=False)
    variety: Mapped[str] = mapped_column(String(255), nullable=False)
    min_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    max_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    modal_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    arrival_tonnes: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    # True for rows from seed_sample.py — never treat as live market prices.
    is_sample: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class Mandi(Base):
    __tablename__ = "mandis"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    state: Mapped[str] = mapped_column(String(255), nullable=False)
    district: Mapped[str] = mapped_column(String(255), nullable=False)
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    # exact | district_centre (legacy: market, manual, district_fallback).
    coord_source: Mapped[str | None] = mapped_column(String(32))
    coord_checked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class IngestRun(Base):
    """One ingestion attempt, used to compare later runs with recent days."""

    __tablename__ = "ingest_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_time: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    data_date: Mapped[dt.date | None] = mapped_column(Date)
    received: Mapped[int] = mapped_column(Integer, nullable=False)
    inserted: Mapped[int] = mapped_column(Integer, nullable=False)
    updated: Mapped[int] = mapped_column(Integer, nullable=False)
    rejected: Mapped[int] = mapped_column(Integer, nullable=False)
    retries: Mapped[int] = mapped_column(Integer, nullable=False)
    pages: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    message: Mapped[str | None] = mapped_column(String(512))


class IngestStateDay(Base):
    """Per (market date, state) ingest completeness for coverage and signals.

    ``complete`` means every page for that state was fetched. ``partial`` means
    the run stopped early (cap, timeout, stall, short page). ``next_offset`` is
    where a later run should resume.
    """

    __tablename__ = "ingest_state_days"
    __table_args__ = (
        UniqueConstraint(
            "data_date",
            "state",
            name="uq_ingest_state_days_date_state",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    data_date: Mapped[dt.date] = mapped_column(Date, nullable=False)
    state: Mapped[str] = mapped_column(String(255), nullable=False)
    pages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # "complete" | "partial"
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    next_offset: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    message: Mapped[str | None] = mapped_column(String(512))


class ChatLog(Base):
    """One farmer question, the agent answer, and every tool call for evaluation."""

    __tablename__ = "chat_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str] = mapped_column(Text, nullable=False)
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)


class Alert(Base):
    """Price alert: fire once when modal crosses target above or below.

    ``owner_token`` scopes public CRUD to one browser/device. Legacy rows may
    have NULL (pre-auth alerts); those stay in the DB but are invisible to
    public alert routes. Ingest ``check_alerts`` still evaluates every active row.
    """

    __tablename__ = "alerts"
    __table_args__ = (Index("ix_alerts_owner_token", "owner_token"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    crop: Mapped[str] = mapped_column(String(255), nullable=False)
    mandi: Mapped[str] = mapped_column(String(255), nullable=False)
    target_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    # "above" | "below"
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    # Device-scoped secret from X-Device-Token. Nullable for legacy rows only.
    owner_token: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    triggered_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    triggered_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    triggered_price_date: Mapped[dt.date | None] = mapped_column(Date)
