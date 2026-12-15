"""Bot unit tests with a fake backend (no Telegram network)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.backend_client import BackendChatClient, BackendError
from app.copy import normalize_language, t
from app.handlers import (
    CHAT_KEY,
    STORE_KEY,
    TRANSCRIBE_KEY,
    cmd_start,
    on_text,
    on_voice,
)
from app.language_store import LanguageStore
from app.transcribe import TranscriptionError


@pytest.fixture
def store(tmp_path: Path) -> LanguageStore:
    return LanguageStore(tmp_path / "langs.sqlite3")


def test_default_language_is_hindi(store: LanguageStore) -> None:
    assert store.get_language(42) == "hi"


def test_set_and_get_language(store: LanguageStore) -> None:
    assert store.set_language(7, "en") == "en"
    assert store.get_language(7) == "en"
    assert store.set_language(7, "HI") == "hi"
    assert store.get_language(7) == "hi"


def test_normalize_language() -> None:
    assert normalize_language(None) == "hi"
    assert normalize_language("en-US") == "en"
    assert normalize_language("hindi") == "hi"


def test_copy_try_again_both_languages() -> None:
    assert "try again" in t("en", "try_again").casefold()
    assert "कोशिश" in t("hi", "try_again")


@pytest.mark.asyncio
async def test_backend_client_posts_language(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class FakeResponse:
        status_code = 200
        text = '{"answer":"ok"}'

        def json(self) -> dict[str, str]:
            return {"answer": "Bhopal mein bhav 4300 hai."}

    class FakeAsyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> FakeAsyncClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, json: dict[str, object]) -> FakeResponse:
            captured["url"] = url
            captured["json"] = json
            return FakeResponse()

    monkeypatch.setattr("app.backend_client.httpx.AsyncClient", FakeAsyncClient)
    client = BackendChatClient("http://127.0.0.1:8000")
    answer = await client.ask("Soybean ka bhav?", "hi")
    assert "4300" in answer
    assert captured["url"] == "http://127.0.0.1:8000/chat"
    assert captured["json"] == {"message": "Soybean ka bhav?", "language": "hi"}


@pytest.mark.asyncio
async def test_backend_client_raises_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        status_code = 503
        text = '{"detail":"busy"}'

        def json(self) -> dict[str, str]:
            return {"detail": "busy"}

    class FakeAsyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> FakeAsyncClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, json: dict[str, object]) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setattr("app.backend_client.httpx.AsyncClient", FakeAsyncClient)
    client = BackendChatClient("http://example.test")
    with pytest.raises(BackendError):
        await client.ask("hello", "en")


@pytest.mark.asyncio
async def test_on_text_uses_saved_language_and_replies(
    store: LanguageStore,
) -> None:
    store.set_language(99, "en")
    chat_client = AsyncMock()
    chat_client.ask = AsyncMock(return_value="Sell guidance: Wait. Range ₹4000–4200.")

    update = MagicMock()
    update.effective_chat = SimpleNamespace(id=99)
    update.effective_message = MagicMock()
    update.effective_message.text = "Should I sell soybean?"
    update.effective_message.reply_text = AsyncMock()

    context = MagicMock()
    context.application.bot_data = {
        STORE_KEY: store,
        CHAT_KEY: chat_client,
    }
    context.bot.send_chat_action = AsyncMock()

    await on_text(update, context)

    chat_client.ask.assert_awaited_once_with("Should I sell soybean?", "en")
    update.effective_message.reply_text.assert_awaited()
    sent = update.effective_message.reply_text.await_args.args[0]
    assert "Wait" in sent


@pytest.mark.asyncio
async def test_on_text_friendly_error_does_not_raise(store: LanguageStore) -> None:
    store.set_language(1, "hi")
    chat_client = AsyncMock()
    chat_client.ask = AsyncMock(side_effect=BackendError("down"))

    update = MagicMock()
    update.effective_chat = SimpleNamespace(id=1)
    update.effective_message = MagicMock()
    update.effective_message.text = "भाव?"
    update.effective_message.reply_text = AsyncMock()

    context = MagicMock()
    context.application.bot_data = {STORE_KEY: store, CHAT_KEY: chat_client}
    context.bot.send_chat_action = AsyncMock()

    await on_text(update, context)
    sent = update.effective_message.reply_text.await_args.args[0]
    assert "कोशिश" in sent


@pytest.mark.asyncio
async def test_on_voice_shows_heard_then_chat(store: LanguageStore) -> None:
    store.set_language(5, "en")
    chat_client = AsyncMock()
    chat_client.ask = AsyncMock(return_value="Modal price is 4100.")
    transcriber = AsyncMock()
    transcriber.transcribe = AsyncMock(return_value="soybean price in Bhopal")

    voice_file = MagicMock()
    voice_file.download_as_bytearray = AsyncMock(return_value=bytearray(b"ogg"))

    update = MagicMock()
    update.effective_chat = SimpleNamespace(id=5)
    update.effective_message = MagicMock()
    update.effective_message.voice = SimpleNamespace(file_id="file-1")
    update.effective_message.reply_text = AsyncMock()

    context = MagicMock()
    context.application.bot_data = {
        STORE_KEY: store,
        CHAT_KEY: chat_client,
        TRANSCRIBE_KEY: transcriber,
    }
    context.bot.get_file = AsyncMock(return_value=voice_file)
    context.bot.send_chat_action = AsyncMock()

    await on_voice(update, context)

    assert update.effective_message.reply_text.await_count >= 2
    first = update.effective_message.reply_text.await_args_list[0].args[0]
    assert first.startswith("I heard:")
    assert "soybean price in Bhopal" in first
    chat_client.ask.assert_awaited_once_with("soybean price in Bhopal", "en")


@pytest.mark.asyncio
async def test_on_voice_transcribe_fail_friendly(store: LanguageStore) -> None:
    store.set_language(5, "en")
    transcriber = AsyncMock()
    transcriber.transcribe = AsyncMock(side_effect=TranscriptionError("gemini_failed"))

    voice_file = MagicMock()
    voice_file.download_as_bytearray = AsyncMock(return_value=bytearray(b"ogg"))

    update = MagicMock()
    update.effective_chat = SimpleNamespace(id=5)
    update.effective_message = MagicMock()
    update.effective_message.voice = SimpleNamespace(file_id="file-1")
    update.effective_message.reply_text = AsyncMock()

    context = MagicMock()
    context.application.bot_data = {
        STORE_KEY: store,
        CHAT_KEY: AsyncMock(),
        TRANSCRIBE_KEY: transcriber,
    }
    context.bot.get_file = AsyncMock(return_value=voice_file)
    context.bot.send_chat_action = AsyncMock()

    await on_voice(update, context)
    sent = update.effective_message.reply_text.await_args.args[0]
    assert "could not understand" in sent.casefold()


@pytest.mark.asyncio
async def test_cmd_start_sends_welcome_and_buttons(store: LanguageStore) -> None:
    update = MagicMock()
    update.effective_chat = SimpleNamespace(id=3)
    update.message = MagicMock()
    update.message.reply_text = AsyncMock()

    context = MagicMock()
    context.application.bot_data = {STORE_KEY: store}

    await cmd_start(update, context)
    update.message.reply_text.assert_awaited()
    kwargs = update.message.reply_text.await_args.kwargs
    assert "reply_markup" in kwargs
    text = update.message.reply_text.await_args.args[0]
    assert "मंडी मित्र" in text or "MandiMitra" in text
