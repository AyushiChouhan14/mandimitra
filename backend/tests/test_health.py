"""Tests for the health check and API docs."""

from fastapi.testclient import TestClient
from sqlalchemy import inspect

from app.db import engine
from app.main import app


def test_health_docs_and_tables() -> None:
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok", "sample_mode": False}

        docs = client.get("/docs")
        assert docs.status_code == 200
        assert "swagger" in docs.text.lower()

        schema = client.get("/openapi.json")
        assert schema.status_code == 200
        assert "/health" in schema.json()["paths"]

    tables = set(inspect(engine).get_table_names())
    assert {"prices", "mandis"} <= tables
