"""Settings, read from environment variables prefixed with TIDYDOC_ (see .env.example)."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TIDYDOC_", env_file=".env", extra="ignore")

    production: bool = False
    database_url: str = "sqlite:///./data/tidydoc.db"
    storage_dir: Path = Path("data/files")

    # "1:<key>", newest first when there are several. Create one with: python -m app.cli new-key
    master_keys: SecretStr = SecretStr("")

    session_days: int = Field(14, ge=1, le=90)
    max_upload_mb: int = Field(20, ge=1, le=100)
    daily_documents: int = Field(30, ge=1)
    keep_files_hours: int = Field(24, ge=1)
    workers: int = Field(2, ge=1, le=16)
    render_timeout: int = Field(120, ge=10)

    # Optional: any OpenAI-compatible chat endpoint, used only for wording the rules cannot read.
    ai_base_url: str = ""
    ai_api_key: SecretStr = SecretStr("")
    ai_model: str = ""

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
