"""Sample DB seeder writes only to sample.db and refuses live DATABASE_URL."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from app.models import Mandi, Price
from scripts import seed_sample


def test_refuse_live_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://user:secret@ep.example.neon.tech/neondb",
    )
    assert seed_sample.refuse_live_database_url() is not None

    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert seed_sample.refuse_live_database_url() is None


def test_seed_sample_writes_only_sample_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    sample_path = tmp_path / "sample.db"
    url = f"sqlite:///{sample_path}"

    # Point module constants at the temp file for this test.
    monkeypatch.setattr(seed_sample, "SAMPLE_DB_PATH", sample_path)
    monkeypatch.setattr(seed_sample, "SAMPLE_DATABASE_URL", url)

    summary = seed_sample.seed_sample_db(database_url=url)
    assert summary["status"] == "ok"
    assert summary["prices"] == 60 * 5 * 4
    assert sample_path.is_file()

    engine = create_engine(url)
    factory = sessionmaker(bind=engine, autoflush=False)
    with factory() as session:
        prices = session.scalars(select(Price)).all()
        mandis = session.scalars(select(Mandi)).all()
        assert len(prices) == 60 * 5 * 4
        assert len(mandis) == 4
        assert {row.commodity for row in prices} == {
            "Wheat",
            "Soyabean",
            "Gram",
            "Mustard",
            "Masur Dal",
        }
        assert all(row.state == "Madhya Pradesh" for row in prices)
    engine.dispose()


def test_seed_sample_rejects_non_sample_url() -> None:
    with pytest.raises(RuntimeError, match="sample.db"):
        seed_sample.seed_sample_db(database_url="sqlite:///other.db")
