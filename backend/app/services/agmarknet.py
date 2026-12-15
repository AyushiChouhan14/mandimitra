"""AGMARKNET client for the data.gov.in price resources.

Records stored from this module come from an API response. Missing prices stay
null. This module does not invent prices and does not label sample rows as live.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import Price

BASE_URL = "https://api.data.gov.in/resource"
USER_AGENT = "MandiMitra/0.1"
DEFAULT_TIMEOUT_SECONDS = 300.0
# data.gov.in hangs requests that advertise the default python-httpx user agent.
_TIMEOUT = httpx.Timeout(connect=10.0, read=DEFAULT_TIMEOUT_SECONDS, write=10.0, pool=10.0)

# Current Daily Price of Various Commodities from Various Markets (Mandi).
# One snapshot. Filters: state, district, market, commodity. arrival_date is
# returned on each row and is not an exposed filter.
CURRENT_DAILY_RESOURCE_ID = "9ef84268-d588-465a-a308-a864a43d0070"
# Variety-wise Daily Market Prices. Filters include Arrival_Date.
HISTORICAL_RESOURCE_ID = "35985678-0d79-46b4-9ed6-6f13308a1d24"

_STATUS_MESSAGES = {
    401: "AGMARKNET rejected the API key (HTTP 401)",
    403: "AGMARKNET refused access (HTTP 403)",
    404: "AGMARKNET resource was not found (HTTP 404)",
    429: "AGMARKNET rate limit was exceeded (HTTP 429)",
    500: "AGMARKNET returned an internal error (HTTP 500)",
    502: "AGMARKNET is unavailable (HTTP 502)",
    503: "AGMARKNET is temporarily unavailable (HTTP 503)",
}

_FIELD_NAMES = {
    "state": "state",
    "district": "district",
    "market": "market",
    "commodity": "commodity",
    "variety": "variety",
    "grade": "grade",
    "arrival_date": "date",
    "date": "date",
    "min_price": "min_price",
    "max_price": "max_price",
    "modal_price": "modal_price",
    "min_x0020_price": "min_price",
    "max_x0020_price": "max_price",
    "modal_x0020_price": "modal_price",
    "price_unit": "price_unit",
    "arrival_tonnes": "arrival_tonnes",
}
_MISSING_PRICE = {"", "na", "n/a", "n.a", "n.a.", "nr", "null", "none", "-", "--"}
_RUPEE_QUINTAL = {"rsquintal", "rsperquintal", "inrquintal", "inrperquintal", "rupeesperquintal"}
_DATE_FORMATS = ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y")
_KEY_BREAKS = re.compile(r"[^a-z0-9]+")
_RESOURCE_ID = re.compile(r"[A-Za-z0-9_-]+")
_PRICE_QUANTUM = Decimal("0.01")
_ARRIVAL_QUANTUM = Decimal("0.001")
_API_KEY_QUERY = re.compile(r"(?i)([?&]api-key=)([^&\s]*)")
_API_KEY_JSON = re.compile(r'(?i)("api-key"\s*:\s*")([^"]*)(")')
_HTTP_URL = re.compile(r"https?://[^\s\"'<>]+")


def redact_sensitive(text: str, *, api_key: str = "") -> str:
    """Remove secrets from diagnostic text. Never leave an API key or query string intact."""

    def _scrub_url(match: re.Match[str]) -> str:
        url = match.group(0)
        if "?" not in url:
            return url
        return f"{url.split('?', 1)[0]}?[redacted]"

    cleaned = _HTTP_URL.sub(_scrub_url, text)
    cleaned = _API_KEY_QUERY.sub(r"\1[redacted]", cleaned)
    cleaned = _API_KEY_JSON.sub(r"\1[redacted]\3", cleaned)
    cleaned = re.sub(r"(?i)(^|[?\s&])api-key=([^\s&]*)", r"\1api-key=[redacted]", cleaned)
    if api_key and len(api_key) >= 4 and api_key in cleaned:
        cleaned = cleaned.replace(api_key, "[redacted]")
    return cleaned


def format_request_error(
    *,
    exception_type: str,
    status_code: int | None = None,
    body: str | None = None,
    api_key: str = "",
) -> str:
    """Build a short, secret-safe diagnostic for logs and ``last_error``."""
    parts = [f"exception_type={exception_type}"]
    if status_code is not None:
        parts.append(f"http_status={status_code}")
    if body is not None:
        snippet = redact_sensitive(body[:200], api_key=api_key)
        parts.append(f"body={snippet}")
    return "; ".join(parts)


class AgmarknetError(Exception):
    """A failed AGMARKNET call or an unusable response. The message never includes the API key."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        detail: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


def timeout_seconds_from_env() -> float:
    raw = os.getenv("AGMARKNET_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError as exc:
        raise AgmarknetError("AGMARKNET_TIMEOUT_SECONDS must be a positive number.") from exc
    if value <= 0:
        raise AgmarknetError("AGMARKNET_TIMEOUT_SECONDS must be a positive number.")
    return value


def build_timeout(seconds: float | None = None) -> httpx.Timeout:
    """Read timeout defaults to 300s. Connect and write stay short."""
    read = DEFAULT_TIMEOUT_SECONDS if seconds is None else float(seconds)
    connect = min(10.0, read)
    write = min(10.0, read)
    return httpx.Timeout(connect=connect, read=read, write=write, pool=connect)


class _Rejected(Exception):
    """A single source row cannot be stored without inventing a value."""


@dataclass(frozen=True)
class NormalizedPrice:
    date: dt.date
    state: str
    district: str
    market: str
    commodity: str
    variety: str
    min_price: Decimal | None = None
    max_price: Decimal | None = None
    modal_price: Decimal | None = None
    arrival_tonnes: Decimal | None = None


@dataclass(frozen=True)
class AgmarknetPage:
    """One validated page. ``records`` are rows accepted from this response only."""

    records: tuple[NormalizedPrice, ...]
    rejected: int
    total: int | None
    limit: int
    offset: int


@dataclass(frozen=True)
class UpsertCounts:
    inserted: int
    updated: int
    rejected: int


@dataclass(frozen=True)
class InsertMissingCounts:
    """Counts for insert-only storage (existing keys are kept, never updated)."""

    inserted: int
    skipped_duplicates: int
    rejected: int


class AgmarknetClient:
    """HTTP client for https://api.data.gov.in/resource/<resource id>."""

    def __init__(
        self,
        api_key: str,
        resource_id: str,
        *,
        base_url: str = BASE_URL,
        transport: httpx.BaseTransport | None = None,
        timeout: httpx.Timeout | None = None,
    ) -> None:
        key = api_key.strip()
        if not key:
            raise AgmarknetError("DATA_GOV_API_KEY is not set")
        resource = resource_id.strip()
        if not _RESOURCE_ID.fullmatch(resource):
            raise AgmarknetError("AGMARKNET_RESOURCE_ID is invalid")
        self._api_key = key
        self._resource_id = resource
        self._url = f"{base_url.rstrip('/')}/{resource}"
        self._http = httpx.Client(
            transport=transport,
            timeout=timeout or _TIMEOUT,
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            follow_redirects=False,
        )

    def __repr__(self) -> str:
        return f"AgmarknetClient(resource_id={self._resource_id!r})"

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> AgmarknetClient:
        loaded = settings or get_settings()
        resource_id = loaded.agmarknet_resource_id.strip()
        if not resource_id:
            raise AgmarknetError("AGMARKNET_RESOURCE_ID is not set")
        return cls(
            api_key=loaded.data_gov_api_key.get_secret_value(),
            resource_id=resource_id,
            timeout=build_timeout(timeout_seconds_from_env()),
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> AgmarknetClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @property
    def timeout(self) -> httpx.Timeout:
        return self._http.timeout

    def fetch_page(
        self,
        *,
        state: str | None = None,
        district: str | None = None,
        market: str | None = None,
        commodity: str | None = None,
        on_date: dt.date | None = None,
        limit: int = 10,
        offset: int = 0,
    ) -> AgmarknetPage:
        """Fetch one page. ``limit`` and ``offset`` are sent unchanged to the API."""
        payload = self.fetch_json(
            state=state,
            district=district,
            market=market,
            commodity=commodity,
            on_date=on_date,
            limit=limit,
            offset=offset,
        )
        return _parse_page(payload, limit=limit, offset=offset)

    def fetch_json(
        self,
        *,
        state: str | None = None,
        district: str | None = None,
        market: str | None = None,
        commodity: str | None = None,
        on_date: dt.date | None = None,
        limit: int = 10,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Fetch one page as the raw JSON object (for inspection before normalize)."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise AgmarknetError("limit must be an integer of at least 1")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise AgmarknetError("offset must be an integer of zero or greater")

        params = self._query_params(
            state=state,
            district=district,
            market=market,
            commodity=commodity,
            on_date=on_date,
            limit=limit,
            offset=offset,
        )
        try:
            response = self._http.get(self._url, params=params)
        except httpx.TimeoutException as exc:
            raise AgmarknetError(
                "AGMARKNET request timed out",
                detail=format_request_error(
                    exception_type=type(exc).__name__,
                    api_key=self._api_key,
                ),
            ) from None
        except httpx.RequestError as exc:
            raise AgmarknetError(
                "AGMARKNET request failed",
                detail=format_request_error(
                    exception_type=type(exc).__name__,
                    api_key=self._api_key,
                ),
            ) from None

        if response.status_code != 200:
            raise self._status_error(response) from None
        try:
            payload = response.json()
        except ValueError as exc:
            raise AgmarknetError(
                "AGMARKNET returned a response that is not valid JSON",
                status_code=response.status_code,
                detail=format_request_error(
                    exception_type=type(exc).__name__,
                    status_code=response.status_code,
                    body=response.text,
                    api_key=self._api_key,
                ),
            ) from None
        if not isinstance(payload, dict):
            raise AgmarknetError("AGMARKNET returned an invalid response")
        return payload

    def _query_params(
        self,
        *,
        state: str | None,
        district: str | None,
        market: str | None,
        commodity: str | None,
        on_date: dt.date | None,
        limit: int,
        offset: int,
    ) -> dict[str, str]:
        names = _filter_names(self._resource_id)
        if on_date is not None and names["date"] is None:
            raise AgmarknetError(
                "This AGMARKNET resource does not support a date filter. "
                "The current daily price resource publishes one snapshot and ignores arrival_date."
            )
        params = {
            "api-key": self._api_key,
            "format": "json",
            "limit": str(limit),
            "offset": str(offset),
        }
        values = {
            "state": _blank_to_none(state),
            "district": _blank_to_none(district),
            "market": _blank_to_none(market),
            "commodity": _blank_to_none(commodity),
        }
        for logical_name, value in values.items():
            field_name = names[logical_name]
            if value and field_name:
                params[f"filters[{field_name}]"] = value
        if on_date is not None and names["date"]:
            params[f"filters[{names['date']}]"] = on_date.strftime("%d/%m/%Y")
        return params

    def _status_error(self, response: httpx.Response) -> AgmarknetError:
        status_code = response.status_code
        message = _STATUS_MESSAGES.get(
            status_code,
            f"AGMARKNET request failed (HTTP {status_code})",
        )
        detail = format_request_error(
            exception_type="HTTPStatusError",
            status_code=status_code,
            body=response.text,
            api_key=self._api_key,
        )
        return AgmarknetError(
            self._redact(message),
            status_code=status_code,
            detail=self._redact(detail),
        )

    def _redact(self, message: str) -> str:
        return redact_sensitive(message, api_key=self._api_key)


def normalize_record(raw: object) -> NormalizedPrice | None:
    """Map one API object onto price columns. Return None when the row cannot be stored honestly."""
    if not isinstance(raw, dict):
        return None
    try:
        return _normalize_record(raw)
    except _Rejected:
        return None


def store_records(
    session: Session,
    records: Sequence[NormalizedPrice | Mapping[str, Any]],
) -> UpsertCounts:
    """Insert new prices and update rows with the same date, market, commodity, and variety.

    The session is committed. Optional prices are updated only when the new row
    has a value, so a later payload with a blank price does not wipe a stored one.
    """
    inserted = 0
    updated = 0
    rejected = 0
    for record in records:
        normalized = record if isinstance(record, NormalizedPrice) else normalize_record(record)
        if normalized is None:
            rejected += 1
            continue
        if _upsert_one(session, normalized) == "inserted":
            inserted += 1
        else:
            updated += 1
    session.commit()
    return UpsertCounts(inserted=inserted, updated=updated, rejected=rejected)


def insert_missing_records(
    session: Session,
    records: Sequence[NormalizedPrice | Mapping[str, Any]],
    *,
    commit: bool = True,
) -> InsertMissingCounts:
    """Insert only new date/market/commodity/variety keys. Keep existing rows unchanged.

    Always sets ``is_sample=False`` on new rows. When ``commit`` is False, nothing
    is written — the return counts are a dry-run plan against the current DB.
    """
    inserted = 0
    skipped = 0
    rejected = 0
    pending: set[tuple[dt.date, str, str, str]] = set()
    for record in records:
        normalized = record if isinstance(record, NormalizedPrice) else normalize_record(record)
        if normalized is None:
            rejected += 1
            continue
        key = (normalized.date, normalized.market, normalized.commodity, normalized.variety)
        existing = _find_price(session, normalized)
        if existing is not None or key in pending:
            skipped += 1
            continue
        if not commit:
            pending.add(key)
            inserted += 1
            continue
        session.add(_to_row(normalized))
        try:
            with session.begin_nested():
                session.flush()
            pending.add(key)
            inserted += 1
        except IntegrityError:
            # Concurrent insert of the same key — treat as duplicate, keep existing.
            skipped += 1
    if commit:
        session.commit()
    return InsertMissingCounts(
        inserted=inserted,
        skipped_duplicates=skipped,
        rejected=rejected,
    )


def price_unit_issue(raw: Mapping[str, Any]) -> str | None:
    """Return a short flag when ``price_unit`` is present and not rupees per quintal."""
    fields = _index_fields(raw)
    unit = fields.get("price_unit")
    if unit is None or _is_missing_price(unit):
        return None
    if _is_rupee_quintal(unit):
        return None
    return f"price_unit is not rupees per quintal: {unit!r}"


def column_issues(raw: Mapping[str, Any]) -> list[str]:
    """Flag missing identity/price columns after field-name normalisation."""
    fields = _index_fields(raw)
    issues: list[str] = []
    for name in ("state", "district", "market", "commodity", "date"):
        value = fields.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            issues.append(f"missing column after normalize: {name}")
    if "modal_price" not in fields and "min_price" not in fields and "max_price" not in fields:
        issues.append("missing price columns after normalize: min/max/modal")
    return issues


def _upsert_one(session: Session, record: NormalizedPrice) -> str:
    existing = _find_price(session, record)
    if existing is not None:
        _apply_update(existing, record)
        session.flush()
        return "updated"
    session.add(_to_row(record))
    try:
        with session.begin_nested():
            session.flush()
    except IntegrityError:
        existing = _find_price(session, record)
        if existing is None:
            raise
        _apply_update(existing, record)
        session.flush()
        return "updated"
    return "inserted"


def _find_price(session: Session, record: NormalizedPrice) -> Price | None:
    return session.scalar(
        select(Price).where(
            Price.date == record.date,
            Price.market == record.market,
            Price.commodity == record.commodity,
            Price.variety == record.variety,
        )
    )


def _to_row(record: NormalizedPrice) -> Price:
    return Price(
        date=record.date,
        state=record.state,
        district=record.district,
        market=record.market,
        commodity=record.commodity,
        variety=record.variety,
        min_price=record.min_price,
        max_price=record.max_price,
        modal_price=record.modal_price,
        arrival_tonnes=record.arrival_tonnes,
        is_sample=False,
    )


def _apply_update(row: Price, record: NormalizedPrice) -> None:
    row.state = record.state
    row.district = record.district
    if record.min_price is not None:
        row.min_price = record.min_price
    if record.max_price is not None:
        row.max_price = record.max_price
    if record.modal_price is not None:
        row.modal_price = record.modal_price
    if record.arrival_tonnes is not None:
        row.arrival_tonnes = record.arrival_tonnes


def _normalize_record(raw: Mapping[str, Any]) -> NormalizedPrice:
    fields = _index_fields(raw)
    unit = fields.get("price_unit")
    if unit is not None and not _is_rupee_quintal(unit):
        raise _Rejected
    state = _required_text(fields.get("state"))
    district = _required_text(fields.get("district"))
    market = _required_text(fields.get("market"))
    commodity = _required_text(fields.get("commodity"))
    variety = _optional_text(fields.get("variety"))
    market_date = _parse_date(fields.get("date"))
    return NormalizedPrice(
        date=market_date,
        state=state,
        district=district,
        market=market,
        commodity=commodity,
        variety=variety,
        min_price=_parse_decimal(fields.get("min_price"), _PRICE_QUANTUM),
        max_price=_parse_decimal(fields.get("max_price"), _PRICE_QUANTUM),
        modal_price=_parse_decimal(fields.get("modal_price"), _PRICE_QUANTUM),
        arrival_tonnes=_parse_decimal(fields.get("arrival_tonnes"), _ARRIVAL_QUANTUM),
    )


def _index_fields(raw: Mapping[str, Any]) -> dict[str, Any]:
    indexed: dict[str, Any] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            continue
        canonical = _FIELD_NAMES.get(_KEY_BREAKS.sub("_", key.strip().lower()).strip("_"))
        if canonical and canonical not in indexed:
            indexed[canonical] = value
    return indexed


def _parse_page(payload: object, *, limit: int, offset: int) -> AgmarknetPage:
    if not isinstance(payload, dict):
        raise AgmarknetError("AGMARKNET returned an invalid response")
    status = payload.get("status")
    if isinstance(status, str) and status.strip().lower() not in {"ok", "success"}:
        raise AgmarknetError("AGMARKNET returned an error response")
    raw_records = payload.get("records")
    if not isinstance(raw_records, list):
        raise AgmarknetError("AGMARKNET returned an invalid response")
    accepted: list[NormalizedPrice] = []
    rejected = 0
    for item in raw_records:
        normalized = normalize_record(item)
        if normalized is None:
            rejected += 1
            continue
        accepted.append(normalized)
    return AgmarknetPage(
        records=tuple(accepted),
        rejected=rejected,
        total=_optional_int(payload.get("total")),
        limit=limit,
        offset=offset,
    )


def _filter_names(resource_id: str) -> dict[str, str | None]:
    if resource_id == HISTORICAL_RESOURCE_ID:
        return {
            "state": "State",
            "district": "District",
            "market": "Market",
            "commodity": "Commodity",
            "date": "Arrival_Date",
        }
    return {
        "state": "state",
        "district": "district",
        "market": "market",
        "commodity": "commodity",
        "date": None,
    }


def _required_text(value: object) -> str:
    text = _optional_text(value)
    if not text or len(text) > 255:
        raise _Rejected
    return text


def _optional_text(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _Rejected
    text = value.strip()
    if len(text) > 255:
        raise _Rejected
    return text


def _parse_date(value: object) -> dt.date:
    if isinstance(value, dt.datetime):
        raise _Rejected
    if isinstance(value, dt.date):
        return value
    if not isinstance(value, str):
        raise _Rejected
    text = value.strip()
    for fmt in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise _Rejected


def _parse_decimal(value: object, quantum: Decimal) -> Decimal | None:
    """Parse a reported number. Blank and known missing tokens stay None. Zero stays zero."""
    if _is_missing_price(value):
        return None
    number = _decimal_from(value)
    if number < 0:
        raise _Rejected
    try:
        quantized = number.quantize(quantum, rounding=ROUND_HALF_UP)
    except ArithmeticError as exc:
        raise _Rejected from exc
    _reject_unless_fits(quantized, quantum)
    return quantized


def _is_missing_price(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and value.strip().lower() in _MISSING_PRICE:
        return True
    return False


def _decimal_from(value: object) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float) and not _finite(value):
        raise _Rejected
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        number = Decimal(str(value))
    elif isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text or text.lower() in _MISSING_PRICE:
            raise _Rejected
        try:
            number = Decimal(text)
        except ArithmeticError as exc:
            raise _Rejected from exc
    else:
        raise _Rejected
    if not number.is_finite():
        raise _Rejected
    return number


def _finite(value: float) -> bool:
    return value == value and value not in {float("inf"), float("-inf")}


def _reject_unless_fits(value: Decimal, quantum: Decimal) -> None:
    scale = abs(quantum.as_tuple().exponent)
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int) or exponent < -scale:
        raise _Rejected
    if len(digits) > 12:
        raise _Rejected
    del sign


def _is_rupee_quintal(value: object) -> bool:
    if not isinstance(value, str):
        return False
    compact = "".join(character for character in value.lower() if character.isalnum())
    return compact in _RUPEE_QUINTAL


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _blank_to_none(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return text or None


def _probe_payload(page: AgmarknetPage) -> dict[str, object]:
    return {
        "limit": page.limit,
        "offset": page.offset,
        "records": len(page.records),
        "rejected": page.rejected,
        "source": "agmarknet",
        "status": "ok",
        "total": page.total,
    }


def main() -> int:
    """Fetch one live row and print a sanitized JSON result. Does not write the database."""
    try:
        with AgmarknetClient.from_settings() as client:
            page = client.fetch_page(limit=1, offset=0)
    except AgmarknetError as exc:
        payload: dict[str, object] = {"message": str(exc), "status": "error"}
        if exc.status_code is not None:
            payload["http_status"] = exc.status_code
        if exc.detail:
            payload["last_error"] = exc.detail
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 1
    print(json.dumps(_probe_payload(page), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
