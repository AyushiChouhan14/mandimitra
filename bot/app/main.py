"""Run the MandiMitra Telegram bot (async polling)."""

from __future__ import annotations

import logging
import sys

from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

from app.backend_client import BackendChatClient
from app.config import load_settings, require_telegram_token
from app.handlers import (
    CHAT_KEY,
    STORE_KEY,
    TRANSCRIBE_KEY,
    cmd_help,
    cmd_language,
    cmd_start,
    on_language_button,
    on_text,
    on_unsupported,
    on_voice,
)
from app.language_store import LanguageStore
from app.transcribe import GeminiTranscriber

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
    level=logging.INFO,
)
# Never attach httpx/httpcore debug (could include URLs with secrets in rare setups).
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
_logger = logging.getLogger("mandimitra.bot")


def build_application() -> Application:
    settings = load_settings()
    token = require_telegram_token(settings)

    store = LanguageStore(settings.language_db_path)
    chat_client = BackendChatClient(settings.backend_url)
    transcriber = (
        GeminiTranscriber(settings.llm_api_key, settings.llm_model)
        if settings.llm_api_key
        else None
    )

    application = (
        Application.builder()
        .token(token)
        .build()
    )
    application.bot_data[STORE_KEY] = store
    application.bot_data[CHAT_KEY] = chat_client
    application.bot_data[TRANSCRIBE_KEY] = transcriber

    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("help", cmd_help))
    application.add_handler(CommandHandler("language", cmd_language))
    application.add_handler(CallbackQueryHandler(on_language_button, pattern=r"^lang:"))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    application.add_handler(MessageHandler(filters.VOICE, on_voice))
    application.add_handler(
        MessageHandler(~filters.COMMAND & ~filters.TEXT & ~filters.VOICE, on_unsupported)
    )
    return application


def main() -> int:
    try:
        settings = load_settings()
        _logger.info(
            "starting bot backend_url=%s language_db=%s voice=%s",
            settings.backend_url,
            settings.language_db_path,
            "on" if settings.llm_api_key else "off",
        )
        app = build_application()
    except Exception as exc:  # noqa: BLE001
        # Do not print token values.
        _logger.error("bot failed to start: %s", type(exc).__name__)
        print(str(exc), file=sys.stderr)
        return 1

    app.run_polling(allowed_updates=["message", "callback_query"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
