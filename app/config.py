"""Application configuration loaded from environment variables / .env."""

from functools import lru_cache
from pathlib import Path
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed configuration for the 3CX V20 Wallboard backend."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # 3CX V20 XAPI settings
    threecx_url: str = Field(default="https://pbx.example.com", alias="THREECX_URL")
    threecx_client_id: str = Field(default="", alias="THREECX_CLIENT_ID")
    threecx_api_key: str = Field(default="", alias="THREECX_API_KEY")

    # Admin Basic Auth
    admin_user: str = Field(default="admin", alias="ADMIN_USER")
    admin_pass: str = Field(default="admin", alias="ADMIN_PASS")

    # Mock mode
    mock_mode: bool = Field(default=True, alias="MOCK_MODE")

    # Runtime & storage
    host: str = Field(default="0.0.0.0", alias="HOST")
    port: int = Field(default=8080, alias="PORT")
    database_path: str = Field(default="./data/wallboard.db", alias="DATABASE_PATH")

    # Polling & SSE intervals
    fast_poll_interval_sec: float = Field(default=3.0, alias="FAST_POLL_INTERVAL_SEC")
    slow_poll_interval_sec: float = Field(default=45.0, alias="SLOW_POLL_INTERVAL_SEC")
    heartbeat_interval_sec: float = Field(default=15.0, alias="HEARTBEAT_INTERVAL_SEC")

    # HTTP / Logging
    verify_ssl: bool = Field(default=True, alias="VERIFY_SSL")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    @field_validator("threecx_url")
    @classmethod
    def strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @property
    def db_file(self) -> Path:
        return Path(self.database_path)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
