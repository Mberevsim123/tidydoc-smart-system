"""Settings, read from environment variables prefixed with TIDYDOC_ (see .env.example)."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class SettingsProblem(Exception):
    """The server must not run with these settings. The message never repeats a secret."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TIDYDOC_", env_file=".env", extra="ignore")

    production: bool = False
    database_url: str = "sqlite:///./data/tidydoc.db"
    storage_dir: Path = Path("data/files")

    # "1:<key>", newest first when there are several. Create one with: python -m app.cli new-key
    master_keys: SecretStr = SecretStr("")

    # Shared limits, queue and cache. Required in production; without it everything stays inside one process.
    redis_url: SecretStr = SecretStr("")

    session_days: int = Field(14, ge=1, le=90)
    max_upload_mb: int = Field(20, ge=1, le=100)
    daily_documents: int = Field(30, ge=1)
    daily_cleanings: int = Field(30, ge=1)
    daily_letters: int = Field(50, ge=1)
    keep_files_hours: int = Field(24, ge=1)
    keep_audit_days: int = Field(365, ge=1)  # who did what: ids and counts only
    workers: int = Field(2, ge=1, le=16)  # only without Redis; otherwise start more worker processes
    active_jobs: int = Field(3, ge=1)  # waiting or running at once, per person, all features together
    render_timeout: int = Field(120, ge=10)
    job_timeout: int = Field(900, ge=60)
    job_memory_mb: int = Field(4096, ge=512)  # address space of one job in a worker; Linux only

    uploads_per_hour: int = Field(60, ge=1)
    uploads_per_hour_address: int = Field(300, ge=1)
    corrections_per_hour: int = Field(60, ge=1)
    corrections_per_hour_address: int = Field(300, ge=1)
    cleanings_per_hour: int = Field(60, ge=1)
    cleanings_per_hour_address: int = Field(300, ge=1)
    checks_per_hour: int = Field(120, ge=1)  # "Check again"
    checks_per_hour_address: int = Field(600, ge=1)
    letters_per_hour: int = Field(60, ge=1)
    letters_per_hour_address: int = Field(300, ge=1)
    downloads_per_hour: int = Field(300, ge=1)
    downloads_per_hour_address: int = Field(1500, ge=1)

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
