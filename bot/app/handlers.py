"""Telegram command and message handlers."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from app.backend_client import BackendError
from app.copy import normalize_language, t
from app.transcribe import TranscriptionError

if TYPE_CHECKING:
    from app.backend_client import ChatClient
    from app.language_store import LanguageStore
    from app.transcribe import Transcriber

_logger = logging.getLogger("mandimitra.bot")

# Application.bot_data keys
STORE_KEY = "language_store"
CHAT_KEY = "chat_client"
TRANSCRIBE_KEY = "transcriber"


def _store(context: ContextTypes.DEFAULT_TYPE) -> LanguageStore:
    return context.application.bot_data[STORE_KEY]


def _chat(context: ContextTypes.DEFAULT_TYPE) -> ChatClient:
    return context.application.bot_data[CHAT_KEY]


def _transcriber(context: ContextTypes.DEFAULT_TYPE) -> Transcriber | None:
    return context.application.bot_data.get(TRANSCRIBE_KEY)


def language_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(t("hi", "btn_hi"), callback_data="lang:hi"),
                InlineKeyboardButton(t("en", "btn_en"), callback_data="lang:en"),
            ]
        ]
    )


async def _reply_plain(update: Update, text: str) -> None:
    """Send plain text; fall back without Markdown if formatting fails."""
    message = update.effective_message
    if message is None:
        return
    try:
        await message.reply_text(text)
    except TelegramError:
        try:
            await message.reply_text(text, parse_mode=None)
        except TelegramError:
            _logger.warning("failed to send Telegram reply")


async def _typing(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if chat is None:
        return
    try:
        await context.bot.send_chat_action(chat_id=chat.id, action=ChatAction.TYPING)
    except TelegramError:
        pass


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if chat is None or update.message is None:
        return
    language = _store(context).get_language(chat.id)
    await update.message.reply_text(
        t(language, "welcome"),
        reply_markup=language_keyboard(),
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if chat is None or update.message is None:
        return
    language = _store(context).get_language(chat.id)
    await update.message.reply_text(t(language, "help"))


async def cmd_language(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if chat is None or update.message is None:
        return
    language = _store(context).get_language(chat.id)
    await update.message.reply_text(
        t(language, "language_prompt"),
        reply_markup=language_keyboard(),
    )


async def on_language_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or query.data is None or query.message is None:
        return
    await query.answer()
    chat = update.effective_chat
    if chat is None:
        return
    raw = query.data
    if not raw.startswith("lang:"):
        return
    code = normalize_language(raw.split(":", 1)[1])
    saved = _store(context).set_language(chat.id, code)
    try:
        await query.edit_message_text(t(saved, "language_saved"))
    except TelegramError:
        await query.message.reply_text(t(saved, "language_saved"))


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    message = update.effective_message
    if chat is None or message is None or not message.text:
        return
    text = message.text.strip()
    language = _store(context).get_language(chat.id)
    if not text:
        await _reply_plain(update, t(language, "empty"))
        return
    await _typing(update, context)
    try:
        answer = await _chat(context).ask(text, language)
    except Exception:  # noqa: BLE001
        _logger.warning("chat failed for chat_id=%s", chat.id)
        await _reply_plain(update, t(language, "try_again"))
        return
    await _reply_plain(update, answer)


async def on_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    message = update.effective_message
    if chat is None or message is None or message.voice is None:
        return
    language = _store(context).get_language(chat.id)
    transcriber = _transcriber(context)
    if transcriber is None:
        await _reply_plain(update, t(language, "no_llm_key"))
        return

    await _typing(update, context)
    try:
        voice_file = await context.bot.get_file(message.voice.file_id)
        audio = bytes(await voice_file.download_as_bytearray())
        mime = "audio/ogg"
        transcript = (await transcriber.transcribe(audio, mime)).strip()
    except TranscriptionError as exc:
        key = "no_llm_key" if str(exc) == "missing_llm_key" else "transcribe_fail"
        await _reply_plain(update, t(language, key))
        return
    except Exception:  # noqa: BLE001
        _logger.warning("voice download/transcribe failed chat_id=%s", chat.id)
        await _reply_plain(update, t(language, "transcribe_fail"))
        return

    if not transcript:
        await _reply_plain(update, t(language, "transcribe_fail"))
        return

    await _reply_plain(update, t(language, "heard", text=transcript))
    await _typing(update, context)
    try:
        answer = await _chat(context).ask(transcript, language)
    except (BackendError, Exception):  # noqa: BLE001
        _logger.warning("chat after voice failed chat_id=%s", chat.id)
        await _reply_plain(update, t(language, "try_again"))
        return
    await _reply_plain(update, answer)


async def on_unsupported(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if chat is None or update.effective_message is None:
        return
    # Ignore our own language callbacks / commands handled elsewhere.
    language = _store(context).get_language(chat.id)
    await _reply_plain(update, t(language, "unsupported"))
