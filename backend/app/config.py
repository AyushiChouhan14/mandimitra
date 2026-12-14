"""Runtime settings loaded from the environment."""

from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent


def default_database_url() -> str:
    return f"sqlite:///{BACKEND_DIR / 'mandimitra.db'}"


def sample_database_url() -> str:
    return f"sqlite:///{BACKEND_DIR / 'sample.db'}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = ""
    sample_mode: bool = Field(default=False, validation_alias="SAMPLE_MODE")
    data_gov_api_key: SecretStr = SecretStr("")
    agmarknet_resource_id: str = ""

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


def get_settings() -> Settings:
    return Settings()
