"""Route tests against the temporary database. No live AGMARKNET calls."""

import datetime as dt
from collections.abc import Generator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.db import get_db
from app.main import app
from app.models import Mandi, Price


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


def _add(session: Session, **overrides: object) -> None:
    values: dict[str, object] = {
        "state": "Madhya Pradesh",
        "district": "Indore",
        "market": "Test Mandi",
        "commodity": "Test Wheat",
        "variety": "",
        "date": dt.date(2024, 3, 20),
        "min_price": Decimal("10.00"),
        "max_price": Decimal("20.00"),
        "modal_price": Decimal("15.00"),
        "arrival_tonnes": None,
    }
    values.update(overrides)
    session.add(Price(**values))


def test_crops_returns_distinct_names(session: Session, client: TestClient) -> None:
    _add(session, commodity="Test Wheat", date=dt.date(2024, 3, 1))
    _add(session, commodity="Test Wheat", market="Test Mandi B", date=dt.date(2024, 3, 20))
    _add(session, commodity="Test Rice", market="Test Mandi C", date=dt.date(2024, 2, 1))
    session.commit()

    response = client.get("/crops")

    assert response.status_code == 200
    body = response.json()
    assert body["crops"] == ["Test Rice", "Test Wheat"]
    assert body["data_date"] == "2024-03-20"


def test_mandis_filters_by_state(session: Session, client: TestClient) -> None:
    _add(session, market="Test Indore", district="Indore", date=dt.date(2024, 3, 1))
    _add(session, market="Test Indore", district="Indore", date=dt.date(2024, 3, 20))
    _add(session, market="Test Bhopal", district="Bhopal", date=dt.date(2024, 3, 15))
    _add(
        session,
        market="Test Nagpur",
        state="Maharashtra",
        district="Nagpur",
        date=dt.date(2024, 3, 20),
    )
    session.commit()

    response = client.get("/mandis", params={"state": "Madhya Pradesh"})

    assert response.status_code == 200
    body = response.json()
    assert body["data_date"] == "2024-03-20"
    assert body["mandis"] == [
        {"mandi": "Test Bhopal", "state": "Madhya Pradesh", "district": "Bhopal"},
        {"mandi": "Test Indore", "state": "Madhya Pradesh", "district": "Indore"},
    ]


def test_latest_price_returns_newest_record(session: Session, client: TestClient) -> None:
    _add(
        session,
        date=dt.date(2024, 3, 1),
        min_price=Decimal("10.00"),
        max_price=Decimal("12.00"),
        modal_price=Decimal("11.00"),
    )
    _add(
        session,
        date=dt.date(2024, 3, 20),
        min_price=Decimal("30.00"),
        max_price=Decimal("40.00"),
        modal_price=Decimal("35.00"),
    )
    session.commit()

    response = client.get("/prices/latest", params={"crop": "Test Wheat", "mandi": "Test Mandi"})

    assert response.status_code == 200
    body = response.json()
    assert body["crop"] == "Test Wheat"
    assert body["mandi"] == "Test Mandi"
    assert body["state"] == "Madhya Pradesh"
    assert body["district"] == "Indore"
    assert body["date"] == "2024-03-20"
    assert Decimal(str(body["min_price"])) == Decimal("30.00")
    assert Decimal(str(body["max_price"])) == Decimal("40.00")
    assert Decimal(str(body["modal_price"])) == Decimal("35.00")
    # 2024-03-20 is always more than 3 days before "today" in these tests.
    assert body["is_stale"] is True


def test_latest_price_is_stale_flag_with_fake_old_and_fresh_dates(
    session: Session, client: TestClient
) -> None:
    from app.services.prices import is_price_stale

    old = dt.date.today() - dt.timedelta(days=5)
    fresh = dt.date.today() - dt.timedelta(days=1)

    assert is_price_stale(old) is True
    assert is_price_stale(fresh) is False
    assert is_price_stale(dt.date.today() - dt.timedelta(days=3)) is False
    assert is_price_stale(dt.date.today() - dt.timedelta(days=4)) is True

    _add(session, date=old, modal_price=Decimal("20.00"))
    session.commit()
    old_body = client.get(
        "/prices/latest", params={"crop": "Test Wheat", "mandi": "Test Mandi"}
    ).json()
    assert old_body["date"] == old.isoformat()
    assert old_body["is_stale"] is True

    _add(session, date=fresh, modal_price=Decimal("25.00"))
    session.commit()
    fresh_body = client.get(
        "/prices/latest", params={"crop": "Test Wheat", "mandi": "Test Mandi"}
    ).json()
    assert fresh_body["date"] == fresh.isoformat()
    assert fresh_body["is_stale"] is False

    history = client.get(
        "/prices/history", params={"crop": "Test Wheat", "mandi": "Test Mandi"}
    ).json()
    assert history["data_date"] == fresh.isoformat()
    assert history["is_stale"] is False


def test_price_history_is_ordered_by_date(session: Session, client: TestClient) -> None:
    _add(session, date=dt.date(2024, 1, 1), modal_price=Decimal("5.00"))
    _add(session, date=dt.date(2024, 3, 20), modal_price=Decimal("35.00"))
    _add(session, date=dt.date(2024, 3, 1), modal_price=Decimal("11.00"))
    session.commit()

    response = client.get("/prices/history", params={"crop": "Test Wheat", "mandi": "Test Mandi"})

    assert response.status_code == 200
    body = response.json()
    assert body["data_date"] == "2024-03-20"
    assert body["is_stale"] is True
    assert [row["date"] for row in body["prices"]] == ["2024-03-01", "2024-03-20"]
    assert [Decimal(str(row["modal_price"])) for row in body["prices"]] == [
        Decimal("11.00"),
        Decimal("35.00"),
    ]


def test_compare_orders_mandis_by_modal_price(session: Session, client: TestClient) -> None:
    _add(
        session,
        market="Test Low",
        modal_price=Decimal("10.00"),
        min_price=Decimal("8.00"),
        max_price=Decimal("12.00"),
        arrival_tonnes=Decimal("12.500"),
    )
    _add(
        session,
        market="Test High",
        modal_price=Decimal("40.00"),
        min_price=Decimal("30.00"),
        max_price=Decimal("45.00"),
        arrival_tonnes=Decimal("3.000"),
    )
    _add(session, market="Test Unknown", modal_price=None, min_price=Decimal("5.00"), max_price=None)
    _add(session, market="Test Elsewhere", district="Bhopal", modal_price=Decimal("99.00"))
    session.add_all(
        [
            Mandi(
                name="Test High",
                state="Madhya Pradesh",
                district="Indore",
                latitude=22.72,
                longitude=75.86,
                coord_source="exact",
            ),
            Mandi(
                name="Test Low",
                state="Madhya Pradesh",
                district="Indore",
                latitude=22.72,
                longitude=76.40,
                coord_source="district_centre",
            ),
            Mandi(
                name="Test Unknown",
                state="Madhya Pradesh",
                district="Indore",
                latitude=None,
                longitude=None,
            ),
        ]
    )
    session.commit()

    response = client.get(
        "/compare",
        params={
            "crop": "Test Wheat",
            "district": "Indore",
            "origin_mandi": "Test High",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["data_date"] == "2024-03-20"
    assert body["origin_mandi"] == "Test High"
    assert [row["mandi"] for row in body["mandis"]] == ["Test High", "Test Low", "Test Unknown"]
    assert body["mandis"][0]["date"] == "2024-03-20"
    assert Decimal(str(body["mandis"][0]["modal_price"])) == Decimal("40.00")
    assert Decimal(str(body["mandis"][0]["arrival_tonnes"])) == Decimal("3.000")
    assert body["mandis"][0]["distance_km"] == 0.0
    assert body["mandis"][0]["coord_source"] == "exact"
    assert body["mandis"][1]["distance_km"] is not None
    assert 50.0 < body["mandis"][1]["distance_km"] < 60.0
    assert body["mandis"][1]["coord_source"] == "district_centre"
    assert body["mandis"][2]["modal_price"] is None
    assert body["mandis"][2]["distance_km"] is None
    assert body["mandis"][2]["coord_source"] is None
