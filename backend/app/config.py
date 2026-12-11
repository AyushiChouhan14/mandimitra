"""Runtime settings loaded from the environment."""

from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent


def default_database_url() -> str:
    return f"sqlite:///{BACKEND_DIR / 'mandimitra.db'}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = ""
    data_gov_api_key: SecretStr = SecretStr("")
    agmarknet_resource_id: str = ""

    def resolved_database_url(self) -> str:
        url = self.database_url.strip()
        return url or default_database_url()


def get_settings() -> Settings:
    return Settings()
