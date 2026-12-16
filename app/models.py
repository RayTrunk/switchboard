"""Pydantic data models for boards, KPI states, alerts, and snapshots."""

from __future__ import annotations

import re
from typing import Literal
from pydantic import BaseModel, Field, field_validator

from app.security import validate_outbound_url


AlertLevel = Literal["ok", "warning", "critical"]
AgentStatus = Literal["available", "in_call", "away"]

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9\-]{1,48}[a-z0-9]$|^[a-z0-9]{2,50}$")


class ThresholdConfig(BaseModel):
    wait_warn_sec: int = Field(default=60, ge=1, le=3600)
    wait_crit_sec: int = Field(default=120, ge=1, le=7200)
    queue_len_warn: int = Field(default=3, ge=1, le=500)
    queue_len_crit: int = Field(default=6, ge=1, le=1000)
    sla_target_sec: int = Field(default=30, ge=1, le=600)


class BoardCreate(BaseModel):
    slug: str = Field(..., min_length=2, max_length=50)
    name: str = Field(..., min_length=1, max_length=100)
    queue_numbers: list[str] = Field(default_factory=list)
    wait_warn_sec: int = Field(default=60, ge=1, le=3600)
    wait_crit_sec: int = Field(default=120, ge=1, le=7200)
    queue_len_warn: int = Field(default=3, ge=1, le=500)
    queue_len_crit: int = Field(default=6, ge=1, le=1000)
    sla_target_sec: int = Field(default=30, ge=1, le=600)
    webhook_url: str = Field(default="", max_length=500)
    webhook_cooldown_sec: int = Field(default=300, ge=10, le=86400)
    read_only_token: str | None = Field(default=None, max_length=128)

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not SLUG_RE.match(normalized):
            raise ValueError(
                "Slug muss 2-50 Zeichen lang sein (nur a-z, 0-9 und Bindestrich)."
            )
        return normalized

    @field_validator("queue_numbers")
    @classmethod
    def clean_queues(cls, values: list[str]) -> list[str]:
        return [v.strip() for v in values if v and v.strip()]

    @field_validator("webhook_url")
    @classmethod
    def clean_webhook(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned:
            return validate_outbound_url(cleaned, allow_private_lan=True, resolve_dns=False)
        return cleaned


class BoardUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    queue_numbers: list[str] | None = None
    wait_warn_sec: int | None = Field(default=None, ge=1, le=3600)
    wait_crit_sec: int | None = Field(default=None, ge=1, le=7200)
    queue_len_warn: int | None = Field(default=None, ge=1, le=500)
    queue_len_crit: int | None = Field(default=None, ge=1, le=1000)
    sla_target_sec: int | None = Field(default=None, ge=1, le=600)
    webhook_url: str | None = Field(default=None, max_length=500)
    webhook_cooldown_sec: int | None = Field(default=None, ge=10, le=86400)
    regenerate_token: bool = False

    @field_validator("queue_numbers")
    @classmethod
    def clean_queues(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        return [v.strip() for v in values if v and v.strip()]

    @field_validator("webhook_url")
    @classmethod
    def clean_webhook(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if cleaned:
            return validate_outbound_url(cleaned, allow_private_lan=True, resolve_dns=False)
        return cleaned


class BoardRecord(BaseModel):
    id: int
    slug: str
    name: str
    read_only_token: str
    queue_numbers: list[str]
    wait_warn_sec: int
    wait_crit_sec: int
    queue_len_warn: int
    queue_len_crit: int
    sla_target_sec: int
    webhook_url: str
    webhook_cooldown_sec: int
    created_at: str
    updated_at: str

    @property
    def thresholds(self) -> ThresholdConfig:
        return ThresholdConfig(
            wait_warn_sec=self.wait_warn_sec,
            wait_crit_sec=self.wait_crit_sec,
            queue_len_warn=self.queue_len_warn,
            queue_len_crit=self.queue_len_crit,
            sla_target_sec=self.sla_target_sec,
        )


class AlertItem(BaseModel):
    code: str
    level: AlertLevel
    queue: str | None = None
    message: str


class SummaryKPIs(BaseModel):
    waiting_calls: int = 0
    longest_wait_seconds: int = 0
    active_calls: int = 0
    available_agents: int = 0
    busy_agents: int = 0
    away_agents: int = 0
    total_agents: int = 0
    answered_today: int = 0
    abandoned_today: int = 0
    avg_wait_seconds_today: int = 0
    abandon_rate_pct: float = 0.0
    sla_pct: float = 100.0


class QueueState(BaseModel):
    number: str
    name: str
    waiting_calls: int = 0
    longest_wait_seconds: int = 0
    active_calls: int = 0
    available_agents: int = 0
    answered_today: int = 0
    abandoned_today: int = 0
    avg_wait_seconds_today: int = 0
    abandon_rate_pct: float = 0.0
    sla_pct: float = 100.0
    alert_level: AlertLevel = "ok"


class AgentState(BaseModel):
    extension: str
    name: str
    status: AgentStatus
    status_label: str
    queues: list[str] = Field(default_factory=list)
    logged_in: bool = True
    in_call_seconds: int = 0


class HourlyPoint(BaseModel):
    hour: str
    answered: int = 0
    abandoned: int = 0
    avg_wait_seconds: int = 0
    sla_pct: float = 100.0


class WallboardState(BaseModel):
    board_slug: str
    board_name: str
    updated_at: str
    pbx_connected: bool
    mock_mode: bool
    alert_level: AlertLevel = "ok"
    alerts: list[AlertItem] = Field(default_factory=list)
    summary: SummaryKPIs = Field(default_factory=SummaryKPIs)
    queues: list[QueueState] = Field(default_factory=list)
    agents: list[AgentState] = Field(default_factory=list)
    hourly_trend: list[HourlyPoint] = Field(default_factory=list)
    thresholds: ThresholdConfig = Field(default_factory=ThresholdConfig)


class AgentReportRequest(BaseModel):
    date_from: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_to: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    queue: str | None = Field(default=None, max_length=32)
    reason: str = Field(..., min_length=10, max_length=500)

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        cleaned = " ".join(value.strip().split())
        if len(cleaned) < 10:
            raise ValueError("Begründung muss mindestens 10 Zeichen enthalten.")
        return cleaned


class ReportScheduleCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    enabled: bool = True
    frequency: Literal["daily", "weekly"] = "daily"
    send_time: str = Field(default="18:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    weekday: int = Field(default=4, ge=0, le=6)  # 0=Mo .. 6=So (used for weekly)
    queue_numbers: list[str] = Field(default_factory=list)
    webhook_url: str = Field(..., min_length=8, max_length=500)

    @field_validator("webhook_url")
    @classmethod
    def validate_webhook(cls, value: str) -> str:
        return validate_outbound_url(value.strip(), allow_private_lan=True, resolve_dns=False)


class ReportScheduleRecord(BaseModel):
    id: int
    name: str
    enabled: bool
    frequency: Literal["daily", "weekly"]
    send_time: str
    weekday: int
    queue_numbers: list[str]
    webhook_url: str
    last_sent_at: str | None = None
    created_at: str


class HolidayItemInput(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    day: int = Field(..., ge=1, le=31)
    month: int = Field(..., ge=1, le=12)
    year: int = Field(..., ge=2024, le=2035)


class HolidayApplyRequest(BaseModel):
    year: int = Field(..., ge=2024, le=2035)
    country: str = Field(default="DE", min_length=2, max_length=2)
    state: str = Field(default="", max_length=16)
    groups: list[str] = Field(..., min_length=1)
    holidays: list[HolidayItemInput] = Field(..., min_length=1)
    holiday_prompt: str = Field(default="", max_length=200)


class GroupStateUpdate(BaseModel):
    group_number: str = Field(..., min_length=1, max_length=32)
    state_code: str = Field(default="", max_length=16)


class BlacklistNumberCreate(BaseModel):
    caller_id: str = Field(..., min_length=2, max_length=64)
    description: str = Field(default="", max_length=500)


class SpamCheckRequest(BaseModel):
    number: str = Field(..., min_length=3, max_length=64)
    force_refresh: bool = False


class AppSettingsUpdate(BaseModel):
    threecx_url: str | None = Field(default=None, max_length=300)
    threecx_client_id: str | None = Field(default=None, max_length=128)
    threecx_api_key: str | None = Field(default=None, max_length=512)
    mock_mode: bool | None = None
    verify_ssl: bool | None = None
    system_alert_webhook_url: str | None = Field(default=None, max_length=500)
    clear_system_alert_webhook: bool = False
    system_alert_cooldown_sec: int | None = Field(default=None, ge=60, le=86400)
    backup_max_age_hours: int | None = Field(default=None, ge=1, le=720)
    spam_provider: str | None = Field(default=None, max_length=32)
    spam_api_key: str | None = Field(default=None, max_length=512)
    spam_partner_id: str | None = Field(default=None, max_length=128)
    spam_default_country: str | None = Field(default=None, max_length=2)
    spam_cache_days: int | None = Field(default=None, ge=1, le=90)
    holiday_countries: str | None = Field(default=None, max_length=200)
    default_holiday_country: str | None = Field(default=None, max_length=2)
    ui_language: Literal["auto", "de", "en"] | None = None
    fast_poll_interval_sec: int | None = Field(default=None, ge=3, le=60)
    slow_poll_interval_sec: int | None = Field(default=None, ge=30, le=600)
    static_poll_interval_sec: int | None = Field(default=None, ge=60, le=3600)
    contacts_sync_interval_min: int | None = Field(default=None, ge=0, le=1440)
    admin_user: str | None = Field(default=None, min_length=1, max_length=64)
    admin_pass: str | None = Field(default=None, min_length=6, max_length=128)


class Test3cxConnectionRequest(BaseModel):
    threecx_url: str | None = None
    threecx_client_id: str | None = None
    threecx_api_key: str | None = None
    verify_ssl: bool | None = None


class ContactPayload(BaseModel):
    first_name: str = Field(default="", max_length=100)
    last_name: str = Field(default="", max_length=100)
    company_name: str = Field(default="", max_length=120)
    business: str = Field(default="", max_length=64)
    business2: str = Field(default="", max_length=64)
    phone_number: str = Field(default="", max_length=64)
    mobile2: str = Field(default="", max_length=64)
    home: str = Field(default="", max_length=64)
    business_fax: str = Field(default="", max_length=64)
    other: str = Field(default="", max_length=64)
    email: str = Field(default="", max_length=120)
    title: str = Field(default="", max_length=100)
    department: str = Field(default="", max_length=100)
    tag: str = Field(default="", max_length=64)


class ContactCsvImportRequest(BaseModel):
    csv_text: str = Field(..., min_length=5, max_length=500_000)
    skip_duplicates: bool = True


class UserProfileUpdateRequest(BaseModel):
    extension: str = Field(..., min_length=1, max_length=32)
    profile: Literal["Available", "Away", "Out of office", "Custom 1", "Custom 2"]


class AgentQueueToggleRequest(BaseModel):
    extension: str = Field(..., min_length=1, max_length=32)
    logged_in: bool


class GroupHoursOverrideRequest(BaseModel):
    group_number: str = Field(..., min_length=1, max_length=32)
    mode: Literal["Default", "ForceOpened", "ForceClosed", "ForceBreak", "ForceHoliday"]


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=100)
    password: str = Field(..., min_length=1, max_length=256)


class SwitchTenantRequest(BaseModel):
    tenant_id: int = Field(..., ge=1)


class TenantCreate(BaseModel):
    slug: str = Field(..., min_length=2, max_length=48)
    name: str = Field(..., min_length=2, max_length=100)
    mock_mode: bool = True
    threecx_url: str = Field(default="", max_length=300)
    threecx_client_id: str = Field(default="", max_length=120)
    threecx_api_key: str = Field(default="", max_length=300)
    admin_username: str = Field(default="", max_length=80)
    admin_password: str = Field(default="", max_length=256)

    @field_validator("slug")
    @classmethod
    def validate_tenant_slug(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not re.match(r"^[a-z0-9][a-z0-9-]{1,47}$", normalized) or normalized in {"api", "static", "admin", "login", "health", "board", "t"}:
            raise ValueError("Mandanten-Slug ungültig (nur a-z, 0-9, Bindestrich, 2–48 Zeichen, keine reservierten Namen).")
        return normalized


class TenantUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=100)
    active: bool | None = None


class UserCreate(BaseModel):
    username: str = Field(..., min_length=2, max_length=80)
    display_name: str = Field(default="", max_length=100)
    password: str = Field(..., min_length=6, max_length=256)
    role: Literal["superadmin", "admin", "teamlead"] = "teamlead"
    tenant_id: int | None = None

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not re.match(r"^[a-z0-9._@-]{2,80}$", cleaned):
            raise ValueError("Benutzername darf nur Kleinbuchstaben, Ziffern und . _ @ - enthalten.")
        return cleaned


class UserUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=100)
    password: str | None = Field(default=None, min_length=6, max_length=256)
    role: Literal["superadmin", "admin", "teamlead"] | None = None
    active: bool | None = None
    tenant_id: int | None = None
