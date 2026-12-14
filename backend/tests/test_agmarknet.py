"""Mocked AGMARKNET client and price upsert tests. No live HTTP calls."""

import datetime as dt
import traceback
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Price
from app.services.agmarknet import (
    CURRENT_DAILY_RESOURCE_ID,
    HISTORICAL_RESOURCE_ID,
    AgmarknetClient,
    AgmarknetError,
    UpsertCounts,
    normalize_record,
    store_records,
    timeout_seconds_from_env,
)

_API_KEY = "test-key"


def _client(handler: httpx.MockTransport | object, resource_id: str = CURRENT_DAILY_RESOURCE_ID) -> AgmarknetClient:
    transport = handler if isinstance(handler, httpx.MockTransport) else httpx.MockTransport(handler)
    return AgmarknetClient(api_key=_API_KEY, resource_id=resource_id, transport=transport)


def _row(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "state": "Test State",
        "district": "Test District",
        "market": "Test Market",
        "commodity": "Test Commodity",
        "variety": "Test Variety",
        "arrival_date": "11/12/2026",
        "min_price": "100.50",
        "max_price": "140",
        "modal_price": "120.25",
    }
    values.update(overrides)
    return values


def test_successful_api_response(session: Session) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["api-key"] == _API_KEY
        assert request.url.params["format"] == "json"
        assert request.url.params["filters[state]"] == "Test State"
        assert request.url.params["filters[district]"] == "Test District"
        assert request.url.params["filters[market]"] == "Test Market"
        assert request.url.params["filters[commodity]"] == "Test Commodity"
        assert request.url.params["limit"] == "10"
        assert request.url.params["offset"] == "20"
        assert "filters[arrival_date]" not in request.url.params
        assert request.headers["user-agent"] == "MandiMitra/0.1"
        assert "python-httpx" not in request.headers["user-agent"]
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "total": "3",
                "count": 1,
                "records": [_row()],
            },
        )

    with _client(handler) as client:
        assert client.timeout.connect == 10.0
        assert client.timeout.read == 300.0
        page = client.fetch_page(
            state="Test State",
            district="Test District",
            market="Test Market",
            commodity="Test Commodity",
            limit=10,
            offset=20,
        )

    assert page.total == 3
    assert page.rejected == 0
    assert len(page.records) == 1
    record = page.records[0]
    assert record.date == dt.date(2026, 12, 11)
    assert record.state == "Test State"
    assert record.market == "Test Market"
    assert record.commodity == "Test Commodity"
    assert record.variety == "Test Variety"
    assert record.min_price == Decimal("100.50")
    assert record.max_price == Decimal("140.00")
    assert record.modal_price == Decimal("120.25")
    assert record.arrival_tonnes is None

    counts = store_records(session, page.records)
    assert counts == UpsertCounts(inserted=1, updated=0, rejected=0)
    saved = session.scalars(select(Price)).one()
    assert saved.modal_price == Decimal("120.25")
    assert saved.arrival_tonnes is None


def test_empty_response() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "ok", "total": 0, "records": []})

    with _client(handler) as client:
        page = client.fetch_page()

    assert page.records == ()
    assert page.rejected == 0
    assert page.total == 0


@pytest.mark.parametrize("status_code", [401, 403, 404, 429, 500, 502, 503])
def test_http_error_status_codes(status_code: int) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text="<html>bad gateway</html>")

    with _client(handler) as client:
        with pytest.raises(AgmarknetError) as caught:
            client.fetch_page()

    assert caught.value.status_code == status_code
    assert f"HTTP {status_code}" in str(caught.value)
    assert _API_KEY not in str(caught.value)
    assert "api-key" not in str(caught.value)
    assert caught.value.detail is not None
    assert f"exception_type=HTTPStatusError" in caught.value.detail
    assert f"http_status={status_code}" in caught.value.detail
    assert "body=<html>bad gateway</html>" in caught.value.detail
    rendered = "".join(traceback.format_exception(caught.value))
    assert _API_KEY not in rendered
    assert "api-key" not in rendered


def test_http_error_redacts_api_key_in_body_and_urls() -> None:
    body = (
        "denied api-key=leaked-secret "
        f"see https://api.data.gov.in/resource/x?api-key={_API_KEY}&format=json"
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text=body)

    with _client(handler) as client:
        with pytest.raises(AgmarknetError) as caught:
            client.fetch_page()

    detail = caught.value.detail or ""
    assert "exception_type=HTTPStatusError" in detail
    assert "http_status=502" in detail
    assert "api-key=[redacted]" in detail
    assert "leaked-secret" not in detail
    assert _API_KEY not in detail
    assert "?[redacted]" in detail
    assert f"api-key={_API_KEY}" not in detail


def test_invalid_api_response() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "ok", "message": "missing records"})

    with _client(handler) as client:
        with pytest.raises(AgmarknetError, match="invalid response") as caught:
            client.fetch_page()

    assert _API_KEY not in str(caught.value)


def test_timeout_does_not_expose_the_api_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with _client(handler) as client:
        try:
            client.fetch_page()
        except AgmarknetError as exc:
            rendered = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            assert str(exc) == "AGMARKNET request timed out"
            assert exc.detail == "exception_type=ReadTimeout"
            assert exc.__suppress_context__
            assert _API_KEY not in rendered
            assert "api-key" not in rendered
            return
    raise AssertionError("timeout was not reported")


def test_request_failure_includes_exception_type() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with _client(handler) as client:
        with pytest.raises(AgmarknetError) as caught:
            client.fetch_page()

    assert str(caught.value) == "AGMARKNET request failed"
    assert caught.value.detail == "exception_type=ConnectError"
    assert _API_KEY not in (caught.value.detail or "")


def test_duplicate_records_are_updated(session: Session) -> None:
    first = _row(min_price="10", max_price="20", modal_price="15")
    second = _row(min_price="NA", max_price="", modal_price="18")
    counts = store_records(session, [first, second])
    assert counts == UpsertCounts(inserted=1, updated=1, rejected=0)

    again = store_records(session, [_row(min_price="NA", max_price="", modal_price="19")])
    assert again == UpsertCounts(inserted=0, updated=1, rejected=0)
    saved = session.scalars(select(Price)).one()
    assert saved.min_price == Decimal("10.00")
    assert saved.max_price == Decimal("20.00")
    assert saved.modal_price == Decimal("19.00")


def test_missing_optional_fields(session: Session) -> None:
    counts = store_records(
        session,
        [
            {
                "state": "Test State",
                "district": "Test District",
                "market": "Test Market",
                "commodity": "Test Commodity",
                "variety": "  ",
                "arrival_date": "01/01/2026",
                "min_price": "NA",
                "modal_price": "50",
            }
        ],
    )
    assert counts == UpsertCounts(inserted=1, updated=0, rejected=0)
    saved = session.scalars(select(Price)).one()
    assert saved.variety == ""
    assert saved.min_price is None
    assert saved.max_price is None
    assert saved.modal_price == Decimal("50.00")
    assert saved.arrival_tonnes is None


def test_non_numeric_price_is_rejected(session: Session) -> None:
    counts = store_records(session, [_row(modal_price="not-a-price")])
    assert counts == UpsertCounts(inserted=0, updated=0, rejected=1)
    assert session.scalars(select(Price)).first() is None


def test_historical_field_names_and_date_filter() -> None:
    normalized = normalize_record(
        {
            "State": "Test State",
            "District": "Test District",
            "Market": "Test Market",
            "Commodity": "Test Commodity",
            "Variety": "Test Variety",
            "Arrival_Date": "2026-12-11",
            "Min_Price": "10",
            "Max_Price": "12",
            "Modal_Price": "11",
            "Price_Unit": "Rs./Quintal",
        }
    )
    assert normalized is not None
    assert normalized.date == dt.date(2026, 12, 11)
    assert normalized.modal_price == Decimal("11.00")

    called = False

    def current_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"status": "ok", "records": []})

    with _client(current_handler) as client:
        with pytest.raises(AgmarknetError, match="does not support a date filter"):
            client.fetch_page(on_date=dt.date(2026, 12, 11))
    assert called is False

    def historical_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["filters[State]"] == "Test State"
        assert request.url.params["filters[Arrival_Date]"] == "11/12/2026"
        return httpx.Response(200, json={"status": "ok", "records": []})

    with _client(historical_handler, HISTORICAL_RESOURCE_ID) as client:
        page = client.fetch_page(state="Test State", on_date=dt.date(2026, 12, 11), limit=5, offset=0)
    assert page.records == ()


def test_missing_api_key_is_rejected() -> None:
    settings = Settings(
        database_url="",
        data_gov_api_key=SecretStr(""),
        agmarknet_resource_id=CURRENT_DAILY_RESOURCE_ID,
    )
    with pytest.raises(AgmarknetError, match="DATA_GOV_API_KEY is not set") as caught:
        AgmarknetClient.from_settings(settings)
    assert _API_KEY not in str(caught.value)


def test_timeout_seconds_env_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGMARKNET_TIMEOUT_SECONDS", raising=False)
    assert timeout_seconds_from_env() == 300.0
    monkeypatch.setenv("AGMARKNET_TIMEOUT_SECONDS", "180")
    assert timeout_seconds_from_env() == 180.0


def test_unrecognized_price_unit_is_rejected() -> None:
    assert normalize_record(_row(price_unit="Rs/Kg")) is None
