"""Tests for price alerts: create, validate, trigger, skip sample/stale."""

from __future__ import annotations

import datetime as dt
from collections.abc import Generator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.db import get_db
from app.main import app
from app.models import Price
from app.services.alerts import check_alerts, create_alert


@pytest.fixture
def client(session: Session) -> Generator[TestClient, None, None]:
    bind = session.get_bind()
    factory = sessionmaker(bind=bind, autoflush=False)

    def override_db() -> Generator[Session, None, None]:
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _add_price(
    session: Session,
    *,
    crop: str = "Soyabean",
    mandi: str = "Bhopal",
    modal: str = "4300.00",
    day: dt.date | None = None,
    is_sample: bool = False,
) -> None:
    session.add(
        Price(
            date=day or dt.date.today(),
            state="Madhya Pradesh",
            district="Bhopal",
            market=mandi,
            commodity=crop,
            variety="Yellow",
            min_price=Decimal("4000.00"),
            max_price=Decimal("4500.00"),
            modal_price=Decimal(modal),
            arrival_tonnes=Decimal("10.000"),
            is_sample=is_sample,
        )
    )
    session.commit()


def test_create_alert(session: Session, client: TestClient) -> None:
    _add_price(session)
    response = client.post(
        "/alerts",
        json={
            "crop": "Soyabean",
            "mandi": "Bhopal",
            "target_price": 4500,
            "direction": "above",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["crop"] == "Soyabean"
    assert body["mandi"] == "Bhopal"
    assert Decimal(str(body["target_price"])) == Decimal("4500.00")
    assert body["direction"] == "above"
    assert body["status"] == "active"
    assert body["triggered_at"] is None

    listed = client.get("/alerts").json()
    assert len(listed["active"]) == 1
    assert listed["triggered"] == []


def test_reject_bad_crop(session: Session, client: TestClient) -> None:
    _add_price(session)
    response = client.post(
        "/alerts",
        json={
            "crop": "NoSuchCrop",
            "mandi": "Bhopal",
            "target_price": 4000,
            "direction": "below",
        },
    )
    assert response.status_code == 422
    assert "crop" in response.json()["detail"].casefold()


def test_reject_negative_price(session: Session, client: TestClient) -> None:
    _add_price(session)
    response = client.post(
        "/alerts",
        json={
            "crop": "Soyabean",
            "mandi": "Bhopal",
            "target_price": -10,
            "direction": "above",
        },
    )
    assert response.status_code == 422
    assert "positive" in response.json()["detail"].casefold()


def test_reject_bad_direction(session: Session, client: TestClient) -> None:
    _add_price(session)
    response = client.post(
        "/alerts",
        json={
            "crop": "Soyabean",
            "mandi": "Bhopal",
            "target_price": 4000,
            "direction": "sideways",
        },
    )
    assert response.status_code == 422
    assert "above" in response.json()["detail"].casefold()


def test_trigger_alert_when_price_crosses(session: Session) -> None:
    _add_price(session, modal="4600.00")
    alert = create_alert(
        session,
        crop="Soyabean",
        mandi="Bhopal",
        target_price=4500,
        direction="above",
    )
    assert alert.triggered_at is None

    count = check_alerts(session)
    assert count == 1
    session.refresh(alert)
    assert alert.triggered_at is not None
    assert Decimal(str(alert.triggered_price)) == Decimal("4600.00")
    assert alert.triggered_price_date == dt.date.today()


def test_no_trigger_when_price_has_not_crossed(session: Session) -> None:
    _add_price(session, modal="4200.00")
    alert = create_alert(
        session,
        crop="Soyabean",
        mandi="Bhopal",
        target_price=4500,
        direction="above",
    )
    count = check_alerts(session)
    assert count == 0
    session.refresh(alert)
    assert alert.triggered_at is None


def test_no_trigger_on_sample_data(session: Session) -> None:
    _add_price(session, modal="5000.00", is_sample=True)
    alert = create_alert(
        session,
        crop="Soyabean",
        mandi="Bhopal",
        target_price=4500,
        direction="above",
    )
    count = check_alerts(session)
    assert count == 0
    session.refresh(alert)
    assert alert.triggered_at is None


def test_no_trigger_on_stale_data(session: Session) -> None:
    old = dt.date.today() - dt.timedelta(days=5)
    _add_price(session, modal="5000.00", day=old, is_sample=False)
    alert = create_alert(
        session,
        crop="Soyabean",
        mandi="Bhopal",
        target_price=4500,
        direction="above",
    )
    count = check_alerts(session)
    assert count == 0
    session.refresh(alert)
    assert alert.triggered_at is None


def test_delete_alert(session: Session, client: TestClient) -> None:
    _add_price(session)
    created = client.post(
        "/alerts",
        json={
            "crop": "Soyabean",
            "mandi": "Bhopal",
            "target_price": 4100,
            "direction": "below",
        },
    ).json()
    alert_id = created["id"]
    deleted = client.delete(f"/alerts/{alert_id}")
    assert deleted.status_code == 204
    listed = client.get("/alerts").json()
    assert listed["active"] == []
    assert client.delete(f"/alerts/{alert_id}").status_code == 404
