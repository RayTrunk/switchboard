"""Pydantic data models for boards, KPI states, alerts, and snapshots."""

from __future__ import annotations

import re
from typing import Literal
from pydantic import BaseModel, Field, field_validator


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
        if cleaned and not (
            cleaned.startswith("http://") or cleaned.startswith("https://")
        ):
            raise ValueError("Webhook-URL muss mit http:// oder https:// beginnen.")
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
        if cleaned and not (
            cleaned.startswith("http://") or cleaned.startswith("https://")
        ):
            raise ValueError("Webhook-URL muss mit http:// oder https:// beginnen.")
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
        cleaned = value.strip()
        if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
            raise ValueError("Webhook-URL muss mit http:// oder https:// beginnen.")
        return cleaned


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
    admin_user: str | None = Field(default=None, min_length=1, max_length=64)
    admin_pass: str | None = Field(default=None, min_length=6, max_length=128)


class Test3cxConnectionRequest(BaseModel):
    threecx_url: str | None = None
    threecx_client_id: str | None = None
    threecx_api_key: str | None = None
    verify_ssl: bool | None = None


class AgentQueueToggleRequest(BaseModel):
    extension: str = Field(..., min_length=1, max_length=32)
    logged_in: bool


class GroupHoursOverrideRequest(BaseModel):
    group_number: str = Field(..., min_length=1, max_length=32)
    mode: Literal["Default", "ForceOpened", "ForceClosed", "ForceBreak", "ForceHoliday"]
