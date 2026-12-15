"""Tests for price alerts: auth, scoping, create, validate, trigger, limits."""

from __future__ import annotations

import datetime as dt
from collections.abc import Generator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.db import get_db
from app.main import app
from app.models import Alert, Price
from app.services.alerts import check_alerts, create_alert

DEVICE_A = "a" * 32
DEVICE_B = "b" * 32
HEADERS_A = {"X-Device-Token": DEVICE_A}
HEADERS_B = {"X-Device-Token": DEVICE_B}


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


def _create_body(
    *,
    crop: str = "Soyabean",
    mandi: str = "Bhopal",
    target_price: float = 4500,
    direction: str = "above",
) -> dict[str, object]:
    return {
        "crop": crop,
        "mandi": mandi,
        "target_price": target_price,
        "direction": direction,
    }


def test_missing_token_returns_401(session: Session, client: TestClient) -> None:
    _add_price(session)
    assert client.get("/alerts").status_code == 401
    assert client.post("/alerts", json=_create_body()).status_code == 401
    assert client.delete("/alerts/1").status_code == 401


def test_invalid_token_returns_401(session: Session, client: TestClient) -> None:
    _add_price(session)
    short = {"X-Device-Token": "too-short"}
    weird = {"X-Device-Token": "!" * 32}
    empty = {"X-Device-Token": "   "}
    for headers in (short, weird, empty):
        assert client.get("/alerts", headers=headers).status_code == 401
        assert client.post("/alerts", headers=headers, json=_create_body()).status_code == 401
        assert client.delete("/alerts/1", headers=headers).status_code == 401


def test_create_alert(session: Session, client: TestClient) -> None:
    _add_price(session)
    response = client.post("/alerts", headers=HEADERS_A, json=_create_body())
    assert response.status_code == 200
    body = response.json()
    assert body["crop"] == "Soyabean"
    assert body["mandi"] == "Bhopal"
    assert Decimal(str(body["target_price"])) == Decimal("4500.00")
    assert body["direction"] == "above"
    assert body["status"] == "active"
    assert body["triggered_at"] is None
    assert "owner_token" not in body

    listed = client.get("/alerts", headers=HEADERS_A).json()
    assert len(listed["active"]) == 1
    assert listed["triggered"] == []
    assert "owner_token" not in listed["active"][0]


def test_device_isolation_list_and_delete(session: Session, client: TestClient) -> None:
    _add_price(session)
    created = client.post("/alerts", headers=HEADERS_A, json=_create_body()).json()
    alert_id = created["id"]

    listed_a = client.get("/alerts", headers=HEADERS_A).json()
    assert len(listed_a["active"]) == 1
    listed_b = client.get("/alerts", headers=HEADERS_B).json()
    assert listed_b["active"] == []
    assert listed_b["triggered"] == []

    # Device B cannot delete Device A's alert.
    assert client.delete(f"/alerts/{alert_id}", headers=HEADERS_B).status_code == 404
    assert len(client.get("/alerts", headers=HEADERS_A).json()["active"]) == 1

    # Device A can delete its own.
    assert client.delete(f"/alerts/{alert_id}", headers=HEADERS_A).status_code == 204
    assert client.get("/alerts", headers=HEADERS_A).json()["active"] == []


def test_legacy_null_owner_inaccessible(session: Session, client: TestClient) -> None:
    _add_price(session)
    legacy = Alert(
        crop="Soyabean",
        mandi="Bhopal",
        target_price=Decimal("6000.00"),
        direction="above",
        owner_token=None,
        created_at=dt.datetime.now(dt.timezone.utc),
    )
    session.add(legacy)
    session.commit()
    session.refresh(legacy)
    legacy_id = legacy.id

    listed = client.get("/alerts", headers=HEADERS_A).json()
    assert listed["active"] == []
    assert listed["triggered"] == []
    assert client.delete(f"/alerts/{legacy_id}", headers=HEADERS_A).status_code == 404

    # Row must remain untouched in the database.
    session.refresh(legacy)
    assert legacy.owner_token is None
    assert Decimal(str(legacy.target_price)) == Decimal("6000.00")


def test_max_active_alerts_per_device(session: Session, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings

    monkeypatch.setenv("ALERTS_MAX_PER_DEVICE", "2")
    get_settings.cache_clear()
    try:
        _add_price(session)
        assert (
            client.post(
                "/alerts",
                headers=HEADERS_A,
                json=_create_body(target_price=4100),
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/alerts",
                headers=HEADERS_A,
                json=_create_body(target_price=4200),
            ).status_code
            == 200
        )
        limited = client.post(
            "/alerts",
            headers=HEADERS_A,
            json=_create_body(target_price=4300),
        )
        assert limited.status_code == 429
        assert "maximum" in limited.json()["detail"].casefold()
        # Another device is unaffected.
        assert (
            client.post(
                "/alerts",
                headers=HEADERS_B,
                json=_create_body(target_price=4400),
            ).status_code
            == 200
        )
    finally:
        get_settings.cache_clear()


def test_reject_bad_crop(session: Session, client: TestClient) -> None:
    _add_price(session)
    response = client.post(
        "/alerts",
        headers=HEADERS_A,
        json=_create_body(crop="NoSuchCrop", target_price=4000, direction="below"),
    )
    assert response.status_code == 422
    assert "crop" in response.json()["detail"].casefold()


def test_reject_negative_price(session: Session, client: TestClient) -> None:
    _add_price(session)
    response = client.post(
        "/alerts",
        headers=HEADERS_A,
        json=_create_body(target_price=-10),
    )
    assert response.status_code == 422
    assert "positive" in response.json()["detail"].casefold()


def test_reject_bad_direction(session: Session, client: TestClient) -> None:
    _add_price(session)
    response = client.post(
        "/alerts",
        headers=HEADERS_A,
        json=_create_body(target_price=4000, direction="sideways"),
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
        owner_token=DEVICE_A,
    )
    assert alert.triggered_at is None

    count = check_alerts(session)
    assert count == 1
    session.refresh(alert)
    assert alert.triggered_at is not None
    assert Decimal(str(alert.triggered_price)) == Decimal("4600.00")
    assert alert.triggered_price_date == dt.date.today()


def test_check_alerts_includes_legacy_null_owner(session: Session) -> None:
    """Ingest must still evaluate legacy rows with NULL owner_token."""
    _add_price(session, modal="5000.00")
    legacy = Alert(
        crop="Soyabean",
        mandi="Bhopal",
        target_price=Decimal("4500.00"),
        direction="above",
        owner_token=None,
        created_at=dt.datetime.now(dt.timezone.utc),
    )
    session.add(legacy)
    session.commit()
    session.refresh(legacy)

    assert check_alerts(session) == 1
    session.refresh(legacy)
    assert legacy.triggered_at is not None


def test_no_trigger_when_price_has_not_crossed(session: Session) -> None:
    _add_price(session, modal="4200.00")
    alert = create_alert(
        session,
        crop="Soyabean",
        mandi="Bhopal",
        target_price=4500,
        direction="above",
        owner_token=DEVICE_A,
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
        owner_token=DEVICE_A,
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
        owner_token=DEVICE_A,
    )
    count = check_alerts(session)
    assert count == 0
    session.refresh(alert)
    assert alert.triggered_at is None


def test_delete_alert(session: Session, client: TestClient) -> None:
    _add_price(session)
    created = client.post(
        "/alerts",
        headers=HEADERS_A,
        json=_create_body(target_price=4100, direction="below"),
    ).json()
    alert_id = created["id"]
    deleted = client.delete(f"/alerts/{alert_id}", headers=HEADERS_A)
    assert deleted.status_code == 204
    listed = client.get("/alerts", headers=HEADERS_A).json()
    assert listed["active"] == []
    assert client.delete(f"/alerts/{alert_id}", headers=HEADERS_A).status_code == 404
