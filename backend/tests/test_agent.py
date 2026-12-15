"""Agent tools and POST /chat (with a fake LLM provider)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Generator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.agent.prompt import language_instruction
from app.agent.provider import (
    BUSY_MESSAGE,
    BUSY_MESSAGE_HI,
    ChatMessage,
    GeminiProvider,
    LLMBusyError,
    LLMError,
    LLMTurn,
    ToolCall,
    ToolSpec,
    busy_message,
)
from app.services.chat_protection import (
    chat_global_rate_limiter,
    chat_rate_limiter,
    chat_response_cache,
    client_ip,
    reset_chat_limits,
)
from app.agent.runner import normalize_ui_language, run_chat
from app.agent.tools import TOOL_SPECS, tool_get_price, tool_get_signal, tool_get_trend
from app.db import get_db
from app.main import app
from app.models import ChatLog, Price


class _FakeResponse:
    function_calls = None
    text = "ok"


def _http_error(message: str, code: int) -> Exception:
    err = Exception(message)
    err.code = code  # type: ignore[attr-defined]
    return err


def _provider(
    *,
    generate,
    fallback_model: str | None = None,
    sleeps: list[float] | None = None,
) -> GeminiProvider:
    return GeminiProvider(
        api_key="test-key",
        model="gemini-3.8-flash",
        fallback_model=fallback_model,
        sleep=(sleeps.append if sleeps is not None else lambda _delay: None),
        jitter=lambda: 0.0,
        generate=generate,
    )


def _complete(provider: GeminiProvider) -> LLMTurn:
    return provider.complete(
        system="You are MandiMitra.",
        messages=[ChatMessage(role="user", content="hello")],
        tools=[],
    )


class ScriptedProvider:
    """Returns scripted turns for deterministic chat tests."""

    def __init__(self, turns: list[LLMTurn]) -> None:
        self._turns = list(turns)
        self.calls = 0

    def complete(
        self,
        *,
        system: str,
        messages: list[ChatMessage],
        tools: list[ToolSpec],
    ) -> LLMTurn:
        assert system
        assert tools
        assert messages
        if self.calls >= len(self._turns):
            return LLMTurn(text="Fallback answer.", tool_calls=[])
        turn = self._turns[self.calls]
        self.calls += 1
        return turn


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
    reset_chat_limits()
    chat_response_cache.reset()
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    reset_chat_limits()
    chat_response_cache.reset()


def _seed_price(session: Session) -> None:
    session.add(
        Price(
            date=dt.date.today() - dt.timedelta(days=1),
            state="Madhya Pradesh",
            district="Bhopal",
            market="Bhopal",
            commodity="Soyabean",
            variety="Yellow",
            min_price=Decimal("4200.00"),
            max_price=Decimal("4500.00"),
            modal_price=Decimal("4350.00"),
            arrival_tonnes=Decimal("20.000"),
        )
    )
    session.add(
        Price(
            date=dt.date.today() - dt.timedelta(days=8),
            state="Madhya Pradesh",
            district="Bhopal",
            market="Bhopal",
            commodity="Soyabean",
            variety="Yellow",
            min_price=Decimal("4000.00"),
            max_price=Decimal("4300.00"),
            modal_price=Decimal("4100.00"),
            arrival_tonnes=Decimal("18.000"),
        )
    )
    session.commit()


def test_get_price_tool_returns_stored_modal(session: Session) -> None:
    _seed_price(session)
    result = tool_get_price(session, crop="soybean", mandi="bhopal")
    assert result["ok"] is True
    assert result["crop"] == "Soyabean"
    assert result["mandi"] == "Bhopal"
    assert result["modal_price"] == 4350.0
    assert result["unit"] == "INR per quintal"
    assert result["is_sample"] is False
    assert "price_day_en" in result
    assert "price_day_hi" in result
    assert result["crop_en"] == "Soyabean"
    assert result["crop_hi"] == "सोयाबीन"
    assert result["mandi_en"] == "Bhopal"
    assert result["mandi_hi"] == "भोपाल"
    assert "सोयाबीन" in result["crop_bilingual"]
    assert "भोपाल" in result["mandi_bilingual"]
    assert result["is_stale"] is False


def test_get_price_tool_flags_stale_when_older_than_three_days(session: Session) -> None:
    old = dt.date.today() - dt.timedelta(days=5)
    session.add(
        Price(
            date=old,
            state="Madhya Pradesh",
            district="Bhopal",
            market="Bhopal",
            commodity="Soyabean",
            variety="Yellow",
            min_price=Decimal("4000.00"),
            max_price=Decimal("4300.00"),
            modal_price=Decimal("4100.00"),
            arrival_tonnes=Decimal("18.000"),
        )
    )
    session.commit()

    result = tool_get_price(session, crop="Soyabean", mandi="Bhopal")
    assert result["ok"] is True
    assert result["is_stale"] is True
    assert result["market_date"] == old.isoformat()
    assert result["stale_note_en"]
    assert "local mandi" in result["stale_note_en"].casefold()
    assert result["stale_note_hi"]
    assert "मंडी" in result["stale_note_hi"]


def test_get_price_tool_not_stale_at_three_days(session: Session) -> None:
    session.add(
        Price(
            date=dt.date.today() - dt.timedelta(days=3),
            state="Madhya Pradesh",
            district="Bhopal",
            market="Bhopal",
            commodity="Soyabean",
            variety="Yellow",
            min_price=Decimal("4000.00"),
            max_price=Decimal("4300.00"),
            modal_price=Decimal("4100.00"),
        )
    )
    session.commit()
    result = tool_get_price(session, crop="Soyabean", mandi="Bhopal")
    assert result["ok"] is True
    assert result["is_stale"] is False


def test_get_price_tool_flags_sample_rows(session: Session) -> None:
    from sqlalchemy import select

    from app.models import Price

    _seed_price(session)
    row = session.scalars(select(Price)).first()
    assert row is not None
    row.is_sample = True
    session.commit()

    result = tool_get_price(session, crop="Soyabean", mandi="Bhopal")
    assert result["ok"] is True
    assert result["is_sample"] is True
    assert "sample" in (result["sample_note_en"] or "").casefold()
    assert result["sample_note_hi"]


def test_get_trend_tool_reports_change(session: Session) -> None:
    _seed_price(session)
    result = tool_get_trend(session, crop="Soyabean", mandi="Bhopal", days=30)
    assert result["ok"] is True
    assert result["first_modal"] == 4100.0
    assert result["last_modal"] == 4350.0
    assert result["change_rupees"] == 250.0


def _seed_signal_history(
    session: Session,
    *,
    n: int = 40,
    start: float = 100.0,
    step: float = 2.0,
    end: dt.date | None = None,
    crop: str = "Soyabean",
    mandi: str = "Bhopal",
) -> None:
    last_day = end or dt.date.today()
    day0 = last_day - dt.timedelta(days=n - 1)
    for index in range(n):
        session.add(
            Price(
                date=day0 + dt.timedelta(days=index),
                state="Madhya Pradesh",
                district="Bhopal",
                market=mandi,
                commodity=crop,
                variety="Yellow",
                min_price=Decimal(str(round(start + index * step - 50, 2))),
                max_price=Decimal(str(round(start + index * step + 50, 2))),
                modal_price=Decimal(str(round(start + index * step, 2))),
                arrival_tonnes=Decimal("12.000"),
                is_sample=False,
            )
        )
    session.commit()


def test_get_signal_tool_in_specs() -> None:
    names = {spec.name for spec in TOOL_SPECS}
    assert "get_signal" in names


def test_get_signal_tool_returns_range_confidence_and_reasons(session: Session) -> None:
    _seed_signal_history(session, n=40, start=100.0, step=2.0)

    import app.agent.tools as agent_tools

    original = agent_tools.resolve_rain_for_mandi
    agent_tools.resolve_rain_for_mandi = lambda _db, _mandi: None
    try:
        result = tool_get_signal(session, crop="soybean", mandi="bhopal")
    finally:
        agent_tools.resolve_rain_for_mandi = original

    assert result["ok"] is True
    assert result["signal"] == "Wait"
    assert result["confidence"] in {"low", "medium", "high"}
    assert result["expected_range_low"] < result["expected_range_high"]
    assert "₹" in result["expected_range_en"]
    assert "क्विंटल" in result["expected_range_hi"]
    assert result["data_limited"] is False
    assert result["reasons"]
    assert "en" in result["reasons"][0] and "hi" in result["reasons"][0]
    assert result["confidence_note_en"]
    assert result["confidence_note_hi"]


def test_get_signal_tool_watch_when_stale(session: Session) -> None:
    _seed_signal_history(
        session,
        n=20,
        end=dt.date.today() - dt.timedelta(days=5),
    )

    import app.agent.tools as agent_tools

    original = agent_tools.resolve_rain_for_mandi
    agent_tools.resolve_rain_for_mandi = lambda _db, _mandi: None
    try:
        result = tool_get_signal(session, crop="Soyabean", mandi="Bhopal")
    finally:
        agent_tools.resolve_rain_for_mandi = original

    assert result["ok"] is True
    assert result["signal"] == "Watch"
    assert result["confidence"] == "low"
    assert result["is_stale"] is True
    assert result["data_limited"] is True
    assert result["expected_range_low"] is None
    assert result["expected_range_en"] is None


def test_get_signal_tool_watch_when_short_history(session: Session) -> None:
    _seed_signal_history(session, n=8, step=3.0)

    import app.agent.tools as agent_tools

    original = agent_tools.resolve_rain_for_mandi
    agent_tools.resolve_rain_for_mandi = lambda _db, _mandi: None
    try:
        result = tool_get_signal(session, crop="Soyabean", mandi="Bhopal")
    finally:
        agent_tools.resolve_rain_for_mandi = original

    assert result["ok"] is True
    assert result["signal"] == "Watch"
    assert result["confidence"] == "low"
    assert result["data_limited"] is True
    assert result["history_days"] == 8


def test_run_chat_exposes_get_signal_in_tool_calls(session: Session) -> None:
    _seed_signal_history(session, n=40, start=100.0, step=2.0)

    import app.agent.tools as agent_tools

    original = agent_tools.resolve_rain_for_mandi
    agent_tools.resolve_rain_for_mandi = lambda _db, _mandi: None
    try:
        provider = ScriptedProvider(
            [
                LLMTurn(
                    text=None,
                    tool_calls=[
                        ToolCall(
                            id="1",
                            name="get_signal",
                            arguments={"crop": "Soyabean", "mandi": "Bhopal"},
                        )
                    ],
                ),
                LLMTurn(
                    text=(
                        "Guidance: Wait. Expected range about the tool range. "
                        "Confidence is medium. Not a promise."
                    ),
                    tool_calls=[],
                ),
            ]
        )
        result = run_chat(
            session,
            "Should I sell soybean in Bhopal or wait?",
            provider=provider,
            language="en",
        )
    finally:
        agent_tools.resolve_rain_for_mandi = original

    assert len(result.tool_calls) == 1
    assert result.tool_calls[0].name == "get_signal"
    assert result.tool_calls[0].result["ok"] is True
    assert result.tool_calls[0].result["signal"] == "Wait"
    assert "Wait" in result.answer or "wait" in result.answer.casefold()


def test_run_chat_logs_question_and_tool_calls(session: Session) -> None:
    _seed_price(session)
    provider = ScriptedProvider(
        [
            LLMTurn(
                text=None,
                tool_calls=[
                    ToolCall(
                        id="1",
                        name="get_price",
                        arguments={"crop": "Soyabean", "mandi": "Bhopal"},
                    )
                ],
            ),
            LLMTurn(
                text="Bhopal mein Soyabean ka modal bhav 4350 rupaye prati quintal hai.",
                tool_calls=[],
            ),
        ]
    )
    result = run_chat(
        session,
        "Soybean ka bhav Bhopal mein?",
        provider=provider,
    )
    assert "4350" in result.answer
    assert len(result.tool_calls) == 1
    assert result.tool_calls[0].name == "get_price"
    assert result.log_id is not None

    row = session.get(ChatLog, result.log_id)
    assert row is not None
    assert row.question == "Soybean ka bhav Bhopal mein?"
    assert len(row.tool_calls) == 1
    assert row.tool_calls[0]["name"] == "get_price"


def test_chat_route_with_fake_provider(
    session: Session,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_price(session)
    provider = ScriptedProvider(
        [
            LLMTurn(
                text=None,
                tool_calls=[
                    ToolCall(
                        id="1",
                        name="get_price",
                        arguments={"crop": "Soyabean", "mandi": "Bhopal"},
                    )
                ],
            ),
            LLMTurn(text="Modal price is 4350.", tool_calls=[]),
        ]
    )
    monkeypatch.setattr(
        "app.routes.chat.run_chat",
        lambda db, message, language="en", locale_hint=None: run_chat(
            db,
            message,
            provider=provider,
            language=language,
            locale_hint=locale_hint,
        ),
    )

    response = client.post(
        "/chat",
        json={"message": "Soybean ka bhav Bhopal mein?", "language": "en"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "Modal price is 4350."
    assert body["tools_used"][0]["name"] == "get_price"
    assert body["log_id"] is not None
    assert body["language"] == "en"
    assert "guarantee" in body["disclaimer"].casefold()


def test_chat_route_passes_ui_language_into_prompt(
    session: Session,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_price(session)
    seen: dict[str, str] = {}

    class CaptureProvider:
        def complete(self, *, system: str, messages: list[ChatMessage], tools: list[ToolSpec]) -> LLMTurn:
            seen["system"] = system
            return LLMTurn(text="भोपाल में सोयाबीन का आम भाव 4350 रुपये है।", tool_calls=[])

    monkeypatch.setattr(
        "app.routes.chat.run_chat",
        lambda db, message, language="en", locale_hint=None: run_chat(
            db,
            message,
            provider=CaptureProvider(),
            language=language,
            locale_hint=locale_hint,
        ),
    )

    response = client.post(
        "/chat",
        json={"message": "Soybean ka bhav Bhopal mein?", "language": "hi"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["language"] == "hi"
    assert "आम" in body["disclaimer"] or "गारंटी" in body["disclaimer"]
    assert "Reply in Hindi" in seen["system"]
    assert "UI language setting overrides" in seen["system"]


def test_normalize_ui_language_and_instruction() -> None:
    assert normalize_ui_language("en") == "en"
    assert normalize_ui_language("hi") == "hi"
    assert normalize_ui_language("HI-IN") == "hi"
    assert normalize_ui_language(None) == "en"
    assert "Reply in English" in language_instruction("en")
    assert "crop_en" in language_instruction("en")
    assert "no Devanagari" in language_instruction("en")
    assert "Reply in Hindi" in language_instruction("hi")
    assert "crop_hi" in language_instruction("hi")
    assert "Hinglish" in language_instruction("en")


def test_market_day_phrases_include_calendar_date() -> None:
    from app.agent.tools import _market_day_phrases

    today = dt.date.today()
    yesterday = today - dt.timedelta(days=1)
    older = today - dt.timedelta(days=5)

    today_phrases = _market_day_phrases(today)
    assert today_phrases["en"] == "today's price"
    assert today_phrases["hi"] == "आज का भाव"
    assert today_phrases["is_today"] is True

    y_phrases = _market_day_phrases(yesterday)
    assert y_phrases["is_today"] is False
    assert y_phrases["en"].startswith("yesterday's price (")
    assert y_phrases["en"].endswith(")")
    assert str(yesterday.day) in y_phrases["en"]
    assert y_phrases["hi"].startswith("कल का भाव (")
    assert str(yesterday.day) in y_phrases["hi"]

    older_phrases = _market_day_phrases(older)
    assert older_phrases["is_today"] is False
    assert older_phrases["en"].startswith("price from ")
    assert str(older.day) in older_phrases["en"]
    assert "का भाव" in older_phrases["hi"]


def test_gemini_retries_503_then_succeeds() -> None:
    sleeps: list[float] = []
    attempts = {"n": 0}

    def generate(**_kwargs: object) -> _FakeResponse:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise _http_error("503 UNAVAILABLE high demand", 503)
        return _FakeResponse()

    turn = _complete(_provider(generate=generate, sleeps=sleeps))
    assert turn.text == "ok"
    assert attempts["n"] == 3
    assert sleeps == [1.0, 2.0]


def test_gemini_retries_429_once_then_raises_busy() -> None:
    sleeps: list[float] = []
    attempts = {"n": 0}

    def generate(**_kwargs: object) -> _FakeResponse:
        attempts["n"] += 1
        raise _http_error("429 RESOURCE_EXHAUSTED rate limit", 429)

    provider = _provider(generate=generate, sleeps=sleeps)
    with pytest.raises(LLMBusyError, match="assistant is busy"):
        _complete(provider)
    # Primary: initial call + one retry. No fallback configured.
    assert attempts["n"] == 2
    assert sleeps == [1.0]


def test_gemini_429_retries_once_then_uses_fallback() -> None:
    sleeps: list[float] = []
    models: list[str] = []

    def generate(*, model: str, **_kwargs: object) -> _FakeResponse:
        models.append(model)
        if model == "gemini-3.8-flash":
            raise _http_error("429 RESOURCE_EXHAUSTED rate limit", 429)
        return _FakeResponse()

    turn = _complete(
        _provider(
            generate=generate,
            fallback_model="gemini-3.7-flash",
            sleeps=sleeps,
        )
    )
    assert turn.text == "ok"
    assert models == [
        "gemini-3.8-flash",
        "gemini-3.8-flash",
        "gemini-3.7-flash",
    ]
    assert sleeps == [1.0, 4.0]


def test_gemini_does_not_retry_404() -> None:
    attempts = {"n": 0}

    def generate(**_kwargs: object) -> _FakeResponse:
        attempts["n"] += 1
        raise _http_error("404 models/gemini-old-flash is not found", 404)

    with pytest.raises(LLMError, match="was not found"):
        _complete(_provider(generate=generate, sleeps=[]))
    assert attempts["n"] == 1


def test_gemini_does_not_retry_400() -> None:
    attempts = {"n": 0}

    def generate(**_kwargs: object) -> _FakeResponse:
        attempts["n"] += 1
        raise _http_error("400 INVALID_ARGUMENT bad request", 400)

    with pytest.raises(LLMError, match="Gemini request failed"):
        _complete(_provider(generate=generate, sleeps=[]))
    assert attempts["n"] == 1


def test_gemini_uses_fallback_model_after_primary_retries() -> None:
    sleeps: list[float] = []
    models: list[str] = []

    def generate(*, model: str, **_kwargs: object) -> _FakeResponse:
        models.append(model)
        if model == "gemini-3.8-flash":
            raise _http_error("503 UNAVAILABLE", 503)
        return _FakeResponse()

    turn = _complete(
        _provider(
            generate=generate,
            fallback_model="gemini-3.7-flash",
            sleeps=sleeps,
        )
    )
    assert turn.text == "ok"
    assert models == [
        "gemini-3.8-flash",
        "gemini-3.8-flash",
        "gemini-3.8-flash",
        "gemini-3.7-flash",
    ]
    assert sleeps == [1.0, 2.0, 4.0]


def test_chat_route_returns_friendly_503_when_busy(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_args: object, **_kwargs: object) -> None:
        raise LLMBusyError(BUSY_MESSAGE)

    monkeypatch.setattr("app.routes.chat.run_chat", boom)
    response = client.post("/chat", json={"message": "Soybean ka bhav?", "language": "en"})
    assert response.status_code == 503
    assert response.json()["detail"] == busy_message("en")
    assert "google" not in response.json()["detail"].casefold()
    assert "429" not in response.json()["detail"]
    assert "gemini" not in response.json()["detail"].casefold()

    hi = client.post("/chat", json={"message": "सोयाबीन भाव?", "language": "hi"})
    assert hi.status_code == 503
    assert hi.json()["detail"] == BUSY_MESSAGE_HI


def test_chat_route_rate_limits_by_trusted_forwarded_ip(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"n": 0}

    def fake_run(*_args: object, **_kwargs: object):
        from app.agent.runner import ChatResult

        calls["n"] += 1
        return ChatResult(answer="ok", tool_calls=[], log_id=1, language="en")

    monkeypatch.setattr("app.routes.chat.run_chat", fake_run)
    # Last hop is what the trusted proxy appended.
    headers = {"X-Forwarded-For": "203.0.113.9, 10.0.0.1"}
    for _ in range(10):
        ok = client.post(
            "/chat",
            json={"message": f"q-{_}", "language": "en"},
            headers=headers,
        )
        assert ok.status_code == 200
    blocked = client.post(
        "/chat",
        json={"message": "one more", "language": "en"},
        headers=headers,
    )
    assert blocked.status_code == 429
    assert "minute" in blocked.json()["detail"].casefold()
    assert calls["n"] == 10

    other = client.post(
        "/chat",
        json={"message": "other ip", "language": "en"},
        headers={"X-Forwarded-For": "198.51.100.2"},
    )
    assert other.status_code == 200


def test_chat_rate_limit_ignores_client_spoofed_x_forwarded_for(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changing the leftmost (client-controlled) hop must not open a new bucket."""
    from starlette.requests import Request

    calls = {"n": 0}

    def fake_run(*_args: object, **_kwargs: object):
        from app.agent.runner import ChatResult

        calls["n"] += 1
        return ChatResult(answer="ok", tool_calls=[], log_id=1, language="en")

    monkeypatch.setattr("app.routes.chat.run_chat", fake_run)

    # Simulate Render appending the real peer as the last entry.
    trusted_peer = "203.0.113.50"
    for index in range(10):
        spoofed = f"198.51.100.{index}"
        response = client.post(
            "/chat",
            json={"message": f"spoof-{index}", "language": "en"},
            headers={"X-Forwarded-For": f"{spoofed}, {trusted_peer}"},
        )
        assert response.status_code == 200, response.text

    # Same trusted last hop, new fake leftmost — still limited.
    blocked = client.post(
        "/chat",
        json={"message": "spoof-bypass", "language": "en"},
        headers={"X-Forwarded-For": f"8.8.8.8, {trusted_peer}"},
    )
    assert blocked.status_code == 429
    assert calls["n"] == 10

    # client_ip must prefer the last hop, not the spoofed first.
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "path": "/chat",
        "raw_path": b"/chat",
        "root_path": "",
        "scheme": "http",
        "query_string": b"",
        "headers": [(b"x-forwarded-for", f"1.2.3.4, {trusted_peer}".encode())],
        "client": ("127.0.0.1", 12345),
        "server": ("test", 80),
    }
    assert client_ip(Request(scope)) == trusted_peer


def test_chat_global_rate_limit_caps_all_clients(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"n": 0}

    def fake_run(*_args: object, **_kwargs: object):
        from app.agent.runner import ChatResult

        calls["n"] += 1
        return ChatResult(answer="ok", tool_calls=[], log_id=1, language="en")

    monkeypatch.setattr("app.routes.chat.run_chat", fake_run)
    # Raise per-IP limit so only the global cap binds.
    monkeypatch.setattr(chat_rate_limiter, "_limit", 10_000)
    monkeypatch.setattr(chat_global_rate_limiter, "_limit", 5)

    for index in range(5):
        response = client.post(
            "/chat",
            json={"message": f"global-{index}", "language": "en"},
            headers={"X-Forwarded-For": f"203.0.113.{index}"},
        )
        assert response.status_code == 200
    blocked = client.post(
        "/chat",
        json={"message": "global-over", "language": "en"},
        headers={"X-Forwarded-For": "198.51.100.99"},
    )
    assert blocked.status_code == 429
    assert calls["n"] == 5


def test_chat_route_caches_identical_questions(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"n": 0}

    def fake_run(*_args: object, **_kwargs: object):
        from app.agent.runner import ChatResult

        calls["n"] += 1
        return ChatResult(answer=f"answer-{calls['n']}", tool_calls=[], log_id=calls["n"], language="en")

    monkeypatch.setattr("app.routes.chat.run_chat", fake_run)
    payload = {"message": "Wheat price Indore?", "language": "en"}
    first = client.post("/chat", json=payload)
    second = client.post("/chat", json=payload)
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["answer"] == second.json()["answer"] == "answer-1"
    assert calls["n"] == 1

    different = client.post("/chat", json={"message": "Wheat price Indore?", "language": "hi"})
    assert different.status_code == 200
    assert different.json()["answer"] == "answer-2"
    assert calls["n"] == 2


def test_thought_signature_preserved_on_follow_up_request() -> None:
    """Model functionCall parts must be echoed with thought_signature intact."""
    from google.genai import types

    signature = b"thought-sig-fixture-bytes"
    model_content = types.Content(
        role="model",
        parts=[
            types.Part(
                function_call=types.FunctionCall(
                    name="get_price",
                    args={"crop": "Wheat", "mandi": "Indore"},
                ),
                thought_signature=signature,
            )
        ],
    )

    class _Candidate:
        def __init__(self, content: object) -> None:
            self.content = content

    class _Response:
        def __init__(
            self,
            *,
            content: object | None = None,
            text: str | None = None,
        ) -> None:
            self.candidates = [_Candidate(content)] if content is not None else []
            self.function_calls = None
            self._text = text

        @property
        def text(self) -> str | None:
            return self._text

    captured: list[list[object]] = []
    step = {"n": 0}

    def generate(*, model: str, contents: list[object], config: object) -> _Response:
        del model, config
        captured.append(list(contents))
        step["n"] += 1
        if step["n"] == 1:
            return _Response(content=model_content)
        return _Response(
            content=types.Content(
                role="model",
                parts=[types.Part.from_text(text="Indore Wheat modal is 2000.")],
            ),
            text="Indore Wheat modal is 2000.",
        )

    provider = GeminiProvider(
        api_key="test-key",
        model="gemini-3.8-flash",
        sleep=lambda _delay: None,
        jitter=lambda: 0.0,
        generate=generate,
    )

    first = provider.complete(
        system="sys",
        messages=[ChatMessage(role="user", content="Wheat price in Indore?")],
        tools=[],
    )
    assert len(first.tool_calls) == 1
    assert first.tool_calls[0].name == "get_price"
    assert first.raw_content is model_content
    assert first.raw_content.parts[0].thought_signature == signature

    # Simulate the runner: original model content + one tool response turn.
    follow_up = provider.complete(
        system="sys",
        messages=[
            ChatMessage(role="user", content="Wheat price in Indore?"),
            ChatMessage(
                role="assistant",
                tool_calls=first.tool_calls,
                raw_content=first.raw_content,
            ),
            ChatMessage(
                role="tool",
                content='{"ok": true, "modal_price": 2000}',
                tool_name="get_price",
                tool_call_id=first.tool_calls[0].id,
            ),
        ],
        tools=[],
    )
    assert "2000" in (follow_up.text or "")

    assert len(captured) == 2
    second_contents = captured[1]
    assert len(second_contents) == 3
    echoed_model = second_contents[1]
    assert echoed_model is model_content
    assert echoed_model.parts[0].thought_signature == signature
    assert echoed_model.parts[0].function_call.name == "get_price"
    tool_turn = second_contents[2]
    assert tool_turn.role == "user"
    assert len(tool_turn.parts) == 1
    assert tool_turn.parts[0].function_response is not None
    assert tool_turn.parts[0].function_response.name == "get_price"
    assert echoed_model.parts[0].thought_signature == signature
