"""HTTP client for MandiMitra POST /chat."""

from __future__ import annotations

import logging
from typing import Any, Protocol

import httpx

_logger = logging.getLogger("mandimitra.bot")


class ChatClient(Protocol):
    async def ask(self, message: str, language: str) -> str: ...


class BackendChatClient:
    def __init__(self, backend_url: str, *, timeout: float = 90.0) -> None:
        self._url = f"{backend_url.rstrip('/')}/chat"
        self._timeout = timeout

    async def ask(self, message: str, language: str) -> str:
        payload = {"message": message, "language": language}
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            response = await client.post(self._url, json=payload)
        if response.status_code >= 400:
            # Never log request headers or API keys — status + short body only.
            detail = _safe_detail(response)
            _logger.warning("backend /chat failed status=%s detail=%s", response.status_code, detail)
            raise BackendError(detail or f"HTTP {response.status_code}")
        data: dict[str, Any] = response.json()
        answer = data.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            raise BackendError("empty answer")
        return answer.strip()


class BackendError(RuntimeError):
    pass


def _safe_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
        if isinstance(body, dict) and isinstance(body.get("detail"), str):
            return body["detail"][:200]
    except Exception:  # noqa: BLE001
        pass
    return (response.text or "")[:200]
