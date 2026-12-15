"""Bot settings from the repo-root ``.env`` (never log secrets)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BOT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BOT_DIR.parent
REPO_ENV = REPO_ROOT / ".env"
BOT_ENV = BOT_DIR / ".env"

# Load repo root first, then bot/.env — do not override real process env.
if REPO_ENV.is_file():
    load_dotenv(REPO_ENV, override=False)
if BOT_ENV.is_file():
    load_dotenv(BOT_ENV, override=False)

DEFAULT_BACKEND_URL = "http://127.0.0.1:8000"
DEFAULT_LANGUAGE = "hi"
LANGUAGE_DB_PATH = BOT_DIR / "data" / "bot_languages.sqlite3"


@dataclass(frozen=True)
class BotSettings:
    telegram_bot_token: str
    backend_url: str
    llm_api_key: str
    llm_model: str
    language_db_path: Path


def load_settings() -> BotSettings:
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    backend = (os.getenv("BACKEND_URL") or DEFAULT_BACKEND_URL).strip().rstrip("/")
    llm_key = (os.getenv("LLM_API_KEY") or "").strip()
    model = (os.getenv("LLM_MODEL") or "gemini-3.8-flash").strip() or "gemini-3.8-flash"
    return BotSettings(
        telegram_bot_token=token,
        backend_url=backend or DEFAULT_BACKEND_URL,
        llm_api_key=llm_key,
        llm_model=model,
        language_db_path=LANGUAGE_DB_PATH,
    )


def require_telegram_token(settings: BotSettings) -> str:
    if not settings.telegram_bot_token:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN is missing. Set it in the repo-root .env "
            "(see .env.example)."
        )
    return settings.telegram_bot_token
