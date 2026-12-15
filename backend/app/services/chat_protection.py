"""In-memory rate limit and response cache for POST /chat."""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Price

RATE_LIMIT_PER_MINUTE = 10
GLOBAL_RATE_LIMIT_PER_MINUTE = 60
CACHE_TTL_SECONDS = 300.0
_GLOBAL_KEY = "__global__"


@dataclass(frozen=True)
class CachedChat:
    answer: str
    tools_used: list[dict[str, Any]]
    log_id: int | None
    language: str
    disclaimer: str


class ChatRateLimiter:
    """Sliding-window limiter: at most N requests per rolling 60s per client key."""

    def __init__(self, *, limit: int = RATE_LIMIT_PER_MINUTE, window_seconds: float = 60.0) -> None:
        self._limit = limit
        self._window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, client_key: str, *, now: float | None = None) -> bool:
        moment = time.monotonic() if now is None else now
        with self._lock:
            bucket = self._hits[client_key]
            cutoff = moment - self._window
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self._limit:
                return False
            bucket.append(moment)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


class ChatResponseCache:
    """TTL cache keyed by message + language + market data date."""

    def __init__(self, *, ttl_seconds: float = CACHE_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._entries: dict[tuple[str, str, str], tuple[float, CachedChat]] = {}
        self._lock = threading.Lock()

    def get(
        self,
        *,
        message: str,
        language: str,
        data_date: dt.date | None,
        now: float | None = None,
    ) -> CachedChat | None:
        key = _cache_key(message, language, data_date)
        moment = time.monotonic() if now is None else now
        with self._lock:
            item = self._entries.get(key)
            if item is None:
                return None
            expires_at, payload = item
            if moment >= expires_at:
                del self._entries[key]
                return None
            return payload

    def put(
        self,
        *,
        message: str,
        language: str,
        data_date: dt.date | None,
        value: CachedChat,
        now: float | None = None,
    ) -> None:
        key = _cache_key(message, language, data_date)
        moment = time.monotonic() if now is None else now
        with self._lock:
            self._entries[key] = (moment + self._ttl, value)

    def reset(self) -> None:
        with self._lock:
            self._entries.clear()


chat_rate_limiter = ChatRateLimiter(limit=RATE_LIMIT_PER_MINUTE)
chat_global_rate_limiter = ChatRateLimiter(limit=GLOBAL_RATE_LIMIT_PER_MINUTE)
chat_response_cache = ChatResponseCache()


def client_ip(request: Request) -> str:
    """Client address for rate limiting behind a trusted reverse proxy (e.g. Render).

    Clients can spoof the left side of ``X-Forwarded-For``. A well-behaved proxy
    **appends** the connecting peer, so the **last** entry is the address the
    trusted proxy observed. When the header is missing, use the direct socket peer.
    """
    forwarded = _forwarded_for_header(request)
    if forwarded:
        hops = [part.strip() for part in forwarded.split(",") if part.strip()]
        if hops:
            return hops[-1]
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def allow_chat_request(request: Request) -> bool:
    """True when both the per-IP and global chat caps still have budget."""
    if not chat_global_rate_limiter.allow(_GLOBAL_KEY):
        return False
    return chat_rate_limiter.allow(client_ip(request))


def reset_chat_limits() -> None:
    chat_rate_limiter.reset()
    chat_global_rate_limiter.reset()


def market_data_date(db: Session) -> dt.date | None:
    """Latest stored market date — included in the chat cache key."""
    value = db.scalar(select(func.max(Price.date)))
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    return None


def _forwarded_for_header(request: Request) -> str | None:
    # Starlette lowercases header names; accept either for clarity in tests.
    raw = request.headers.get("x-forwarded-for") or request.headers.get("X-Forwarded-For")
    if raw is None:
        return None
    text = raw.strip()
    return text or None


def _cache_key(message: str, language: str, data_date: dt.date | None) -> tuple[str, str, str]:
    date_part = data_date.isoformat() if data_date is not None else ""
    return (message.strip(), language.strip().casefold(), date_part)
