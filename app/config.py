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

    # Polling, caching & SSE intervals
    fast_poll_interval_sec: float = Field(default=5.0, alias="FAST_POLL_INTERVAL_SEC")
    slow_poll_interval_sec: float = Field(default=90.0, alias="SLOW_POLL_INTERVAL_SEC")
    static_poll_interval_sec: int = Field(default=600, alias="STATIC_POLL_INTERVAL_SEC")
    idle_poll_interval_sec: float = Field(default=30.0, alias="IDLE_POLL_INTERVAL_SEC")
    contacts_sync_interval_min: int = Field(default=120, alias="CONTACTS_SYNC_INTERVAL_MIN")
    heartbeat_interval_sec: float = Field(default=15.0, alias="HEARTBEAT_INTERVAL_SEC")

    # HTTP / Logging
    verify_ssl: bool = Field(default=True, alias="VERIFY_SSL")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    # Multi-country public holiday sync (ISO-2 codes, e.g. DE,AT,CH,US,GB)
    holiday_countries: str = Field(
        default="DE,AT,CH,US,GB,NL,FR,IT,ES,PL,AU,CA",
        alias="HOLIDAY_COUNTRIES",
    )
    default_holiday_country: str = Field(default="DE", alias="DEFAULT_HOLIDAY_COUNTRY")

    # Optional 24/7 IT-Health Webhook (SBC/Trunk/Service/Disk/Backup alerts)
    system_alert_webhook_url: str = Field(default="", alias="SYSTEM_ALERT_WEBHOOK_URL")
    system_alert_cooldown_sec: int = Field(default=900, alias="SYSTEM_ALERT_COOLDOWN_SEC")
    backup_max_age_hours: int = Field(default=48, alias="BACKUP_MAX_AGE_HOURS")

    # Optional Phone Spam Reputation Check (ipqs | phoneblock | tellows)
    spam_provider: str = Field(default="", alias="SPAM_PROVIDER")
    spam_api_key: str = Field(default="", alias="SPAM_API_KEY")
    spam_partner_id: str = Field(default="", alias="SPAM_PARTNER_ID")
    spam_default_country: str = Field(default="DE", alias="SPAM_DEFAULT_COUNTRY")
    spam_cache_days: int = Field(default=7, alias="SPAM_CACHE_DAYS")

    # Default UI language (auto | de | en)
    ui_language: str = Field(default="de", alias="UI_LANGUAGE")

    # Master key for encrypting secrets in SQLite (auto-generated into data/.master.key if empty)
    app_secret_key: str = Field(default="", alias="APP_SECRET_KEY")

    @property
    def holiday_country_list(self) -> list[str]:
        codes = [c.strip().upper() for c in self.holiday_countries.split(",") if len(c.strip()) == 2]
        return codes or ["DE"]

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
