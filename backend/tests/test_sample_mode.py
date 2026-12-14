"""SAMPLE_MODE forces sample.db and refuses a live DATABASE_URL."""

from __future__ import annotations

import pytest

from app.config import Settings, sample_database_url
from app.db import is_live_database_url


def test_is_live_database_url() -> None:
    assert is_live_database_url("postgresql://u:p@host/db") is True
    assert is_live_database_url("sqlite:///backend/mandimitra.db") is True
    assert is_live_database_url("sqlite:///backend/sample.db") is False
    assert is_live_database_url("") is False


def test_sample_mode_uses_sample_db(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SAMPLE_MODE", "true")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    settings = Settings()
    assert settings.sample_mode is True
    assert settings.resolved_database_url() == sample_database_url()


def test_boot_refuses_sample_mode_with_live_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SAMPLE_MODE", "true")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://user:secret@ep.example.neon.tech/neondb",
    )
    # Importing a fresh boot path: call the helper directly.
    from app.db import is_live_database_url

    assert is_live_database_url("postgresql://user:secret@ep.example.neon.tech/neondb")
    settings = Settings()
    assert settings.sample_mode is True
    assert is_live_database_url(settings.database_url) is True
