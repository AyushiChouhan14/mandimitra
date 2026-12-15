"""Runtime settings loaded from the environment."""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Absolute paths from this file — independent of the process cwd.
# config.py → app/ → backend/ → repo root
BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
REPO_ENV_FILE = REPO_ROOT / ".env"
BACKEND_ENV_FILE = BACKEND_DIR / ".env"

_logger = logging.getLogger("mandimitra")


def _load_env_files() -> list[Path]:
    """Load .env from absolute paths (repo root first, then backend/).

    Does not override variables already set in the process environment.
    """
    loaded: list[Path] = []
    for path in (REPO_ENV_FILE, BACKEND_ENV_FILE):
        if path.is_file():
            load_dotenv(path, override=False)
            loaded.append(path)
    return loaded


# Load before Settings reads os.environ / env_file.
_LOADED_ENV_FILES = _load_env_files()


def default_database_url() -> str:
    return f"sqlite:///{BACKEND_DIR / 'mandimitra.db'}"


def sample_database_url() -> str:
    return f"sqlite:///{BACKEND_DIR / 'sample.db'}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Absolute path so cwd (repo root vs backend/) does not matter.
        env_file=str(REPO_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        # Accept LLM_API_KEY and llm_api_key from env / .env.
        populate_by_name=True,
    )

    database_url: str = ""
    sample_mode: bool = Field(default=False, validation_alias="SAMPLE_MODE")
    data_gov_api_key: SecretStr = SecretStr("")
    agmarknet_resource_id: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_provider: str = "gemini"
    # Model ids change over time; override with LLM_MODEL. See provider.DEFAULT_GEMINI_MODEL.
    llm_model: str = "gemini-3.8-flash"
    # Optional one-shot backup if the primary model keeps returning 503/429.
    llm_fallback_model: str = ""
    # Max active (untriggered) alerts per X-Device-Token. Override with ALERTS_MAX_PER_DEVICE.
    alerts_max_per_device: int = Field(default=20, validation_alias="ALERTS_MAX_PER_DEVICE")

    @field_validator("sample_mode", mode="before")
    @classmethod
    def _parse_sample_mode(cls, value: object) -> bool:
        if isinstance(value, bool):
            return value
        if value is None:
            return False
        text = str(value).strip().casefold()
        return text in {"1", "true", "yes", "on"}

    def resolved_database_url(self) -> str:
        if self.sample_mode:
            return sample_database_url()
        url = self.database_url.strip()
        return url or default_database_url()

    def llm_api_key_configured(self) -> bool:
        return bool(self.llm_api_key.get_secret_value().strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()


def log_llm_key_status() -> None:
    """Startup-safe log: never prints the key value."""
    settings = get_settings()
    status = "yes" if settings.llm_api_key_configured() else "no"
    # print so it always shows under uvicorn without extra logger config
    print(f"LLM_API_KEY set: {status}", flush=True)
    _logger.info(
        "Loaded .env from: %s",
        ", ".join(str(path) for path in _LOADED_ENV_FILES) or "(none found)",
    )
