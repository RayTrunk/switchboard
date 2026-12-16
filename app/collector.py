"""3CX V20 XAPI Data Collector with Fast/Slow polling and realistic Mock Mode."""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

import httpx

from app.auth import TokenManager
from app.config import Settings

logger = logging.getLogger(__name__)


@dataclass
class RawPbxData:
    """Latest raw data collected from 3CX XAPI (or generated in Mock Mode)."""

    pbx_connected: bool = False
    mock_mode: bool = False
    last_fast_poll: datetime | None = None
    last_slow_poll: datetime | None = None
    fast_poll_latency_ms: int = 0
    active_calls: list[dict[str, Any]] = field(default_factory=list)
    queues: list[dict[str, Any]] = field(default_factory=list)
    users: list[dict[str, Any]] = field(default_factory=list)
    call_history_today: list[dict[str, Any]] = field(default_factory=list)
    abandoned_calls_today: list[dict[str, Any]] = field(default_factory=list)
    mock_hourly_seed: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    system_status: dict[str, Any] = field(default_factory=dict)
    trunks: list[dict[str, Any]] = field(default_factory=list)
    services: list[dict[str, Any]] = field(default_factory=list)
    event_logs: list[dict[str, Any]] = field(default_factory=list)
    sbcs: list[dict[str, Any]] = field(default_factory=list)
    sip_devices: list[dict[str, Any]] = field(default_factory=list)
    blocklist_total: int = 0
    blocklist_recent: list[dict[str, Any]] = field(default_factory=list)
    blacklist_numbers: list[dict[str, Any]] = field(default_factory=list)
    pbx_audit_log: list[dict[str, Any]] = field(default_factory=list)
    ring_groups: list[dict[str, Any]] = field(default_factory=list)
    groups: list[dict[str, Any]] = field(default_factory=list)
    inbound_rules: list[dict[str, Any]] = field(default_factory=list)
    holidays: list[dict[str, Any]] = field(default_factory=list)
    backups: list[dict[str, Any]] = field(default_factory=list)
    emergency_locations: list[dict[str, Any]] = field(default_factory=list)


class MockDataGenerator:
    """Generates realistic, evolving 3CX live data for testing without a live PBX."""

    def __init__(self) -> None:
        self._rng = random.Random()
        self._queues = [
            {"Number": "800", "Name": "Support DE"},
            {"Number": "801", "Name": "Vertrieb"},
            {"Number": "802", "Name": "VIP Hotline"},
        ]
        self._agents: list[dict[str, Any]] = [
            {"Number": "101", "DisplayName": "Anna Weber", "Queues": ["800", "802"], "Status": "Available", "LoggedIn": True, "InCallSec": 0},
            {"Number": "102", "DisplayName": "Lukas Meyer", "Queues": ["800"], "Status": "Talking", "LoggedIn": True, "InCallSec": 145},
            {"Number": "103", "DisplayName": "Sofia Fischer", "Queues": ["800", "801"], "Status": "Available", "LoggedIn": True, "InCallSec": 0},
            {"Number": "104", "DisplayName": "Jonas Becker", "Queues": ["801"], "Status": "Talking", "LoggedIn": True, "InCallSec": 62},
            {"Number": "105", "DisplayName": "Mia Hoffmann", "Queues": ["800", "801"], "Status": "Available", "LoggedIn": True, "InCallSec": 0},
            {"Number": "106", "DisplayName": "Leon Schäfer", "Queues": ["802", "800"], "Status": "Away", "LoggedIn": True, "InCallSec": 0},
            {"Number": "107", "DisplayName": "Hannah Koch", "Queues": ["801", "802"], "Status": "Available", "LoggedIn": True, "InCallSec": 0},
            {"Number": "108", "DisplayName": "Felix Richter", "Queues": ["800"], "Status": "Talking", "LoggedIn": True, "InCallSec": 210},
            {"Number": "109", "DisplayName": "Clara Klein", "Queues": ["801"], "Status": "Lunch", "LoggedIn": False, "InCallSec": 0},
            {"Number": "110", "DisplayName": "Paul Wolf", "Queues": ["802"], "Status": "Available", "LoggedIn": True, "InCallSec": 0},
        ]
        self._waiting_calls: list[dict[str, Any]] = [
            {"Id": 1001, "QueueNumber": "800", "WaitSeconds": 22, "Caller": "+49 30 5551201"},
            {"Id": 1002, "QueueNumber": "801", "WaitSeconds": 11, "Caller": "+49 89 5559834"},
        ]
        self._next_call_id = 1003
        self._answered_history: list[dict[str, Any]] = []
        self._abandoned_history: list[dict[str, Any]] = []
        self._hourly_seed: dict[str, list[dict[str, Any]]] = {}
        self._seed_daily_history()

    def _seed_daily_history(self) -> None:
        now = datetime.now(timezone.utc)
        start_hour = max(7, now.hour - 6)
        for q in self._queues:
            q_num = q["Number"]
            hourly_list: list[dict[str, Any]] = []
            for h in range(start_hour, now.hour + 1):
                base_answered = self._rng.randint(10, 26)
                base_abandoned = self._rng.randint(0, 3)
                avg_wait = self._rng.randint(14, 38)
                total = base_answered + base_abandoned
                sla_ok = max(0, int(base_answered * self._rng.uniform(0.84, 0.97)))
                sla_pct = round((sla_ok / total) * 100, 1) if total > 0 else 100.0
                hourly_list.append(
                    {
                        "hour": h,
                        "answered": base_answered,
                        "abandoned": base_abandoned,
                        "avg_wait_seconds": avg_wait,
                        "sla_pct": sla_pct,
                    }
                )
                for _ in range(base_answered):
                    wait = max(3, int(self._rng.gauss(avg_wait, 12)))
                    self._answered_history.append(
                        {
                            "QueueNumber": q_num,
                            "Status": "Answered",
                            "WaitSeconds": wait,
                            "Hour": h,
                        }
                    )
                for _ in range(base_abandoned):
                    wait = self._rng.randint(25, 110)
                    self._abandoned_history.append(
                        {
                            "QueueNumber": q_num,
                            "Status": "Abandoned",
                            "WaitSeconds": wait,
                            "Hour": h,
                        }
                    )
            self._hourly_seed[q_num] = hourly_list

    def step_fast(self, step_sec: int = 3) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """Advance live calls and agent states by one fast-poll tick."""
        now_hour = datetime.now(timezone.utc).hour

        # 1. Advance existing waiting calls
        remaining_waiting: list[dict[str, Any]] = []
        for call in self._waiting_calls:
            call["WaitSeconds"] += step_sec
            # Chance of being answered or abandoned
            roll = self._rng.random()
            if call["WaitSeconds"] > 105 and roll < 0.35:
                self._abandoned_history.append(
                    {
                        "QueueNumber": call["QueueNumber"],
                        "Status": "Abandoned",
                        "WaitSeconds": call["WaitSeconds"],
                        "Hour": now_hour,
                    }
                )
                continue
            if call["WaitSeconds"] > 12 and roll < 0.22:
                self._answered_history.append(
                    {
                        "QueueNumber": call["QueueNumber"],
                        "Status": "Answered",
                        "WaitSeconds": call["WaitSeconds"],
                        "Hour": now_hour,
                    }
                )
                # Put an available agent of that queue on a call
                candidates = [
                    a for a in self._agents
                    if call["QueueNumber"] in a["Queues"] and a["Status"] == "Available"
                ]
                if candidates:
                    chosen = self._rng.choice(candidates)
                    chosen["Status"] = "Talking"
                    chosen["InCallSec"] = 3
                continue
            remaining_waiting.append(call)
        self._waiting_calls = remaining_waiting

        # 2. Occasionally spawn a new waiting call
        if len(self._waiting_calls) < 8 and self._rng.random() < 0.45:
            q = self._rng.choice(self._queues)
            self._waiting_calls.append(
                {
                    "Id": self._next_call_id,
                    "QueueNumber": q["Number"],
                    "WaitSeconds": self._rng.randint(1, 6),
                    "Caller": f"+49 {self._rng.randint(30, 89)} 555{self._rng.randint(1000, 9999)}",
                }
            )
            self._next_call_id += 1

        # 3. Advance agent call timers & occasional status changes
        active_calls: list[dict[str, Any]] = []
        for agent in self._agents:
            if agent["Status"] == "Talking":
                agent["InCallSec"] += step_sec
                if agent["InCallSec"] > 40 and self._rng.random() < 0.14:
                    agent["Status"] = "Available"
                    agent["InCallSec"] = 0
                else:
                    active_calls.append(
                        {
                            "Id": 2000 + int(agent["Number"]),
                            "Status": "Talking",
                            "QueueNumber": agent["Queues"][0],
                            "AgentNumber": agent["Number"],
                            "DurationSeconds": agent["InCallSec"],
                        }
                    )
            elif agent["Status"] == "Available":
                if self._rng.random() < 0.04:
                    agent["Status"] = "Away"
            else:
                if agent["LoggedIn"] and self._rng.random() < 0.08:
                    agent["Status"] = "Available"

        # Add waiting calls into ActiveCalls list as 3CX does
        for call in self._waiting_calls:
            active_calls.append(
                {
                    "Id": call["Id"],
                    "Status": "Waiting",
                    "QueueNumber": call["QueueNumber"],
                    "Caller": call["Caller"],
                    "WaitSeconds": call["WaitSeconds"],
                }
            )

        # Build Queues payload with attached Agents
        queues_payload: list[dict[str, Any]] = []
        for q in self._queues:
            q_num = q["Number"]
            q_agents = [
                {
                    "Number": a["Number"],
                    "Name": a["DisplayName"],
                    "LoggedIn": a["LoggedIn"],
                }
                for a in self._agents
                if q_num in a["Queues"]
            ]
            queues_payload.append(
                {
                    "Number": q_num,
                    "Name": q["Name"],
                    "Agents": q_agents,
                }
            )

        users_payload = [
            {
                "Number": a["Number"],
                "FirstName": a["DisplayName"].split(" ")[0],
                "LastName": " ".join(a["DisplayName"].split(" ")[1:]),
                "DisplayName": a["DisplayName"],
                "CurrentProfileName": a["Status"],
                "IsRegistered": True,
                "InCallSeconds": a["InCallSec"],
            }
            for a in self._agents
        ]
        return active_calls, queues_payload, users_payload

    def get_daily_stats(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
        return list(self._answered_history), list(self._abandoned_history), self._hourly_seed

    def get_mock_pbx_health(self) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        active_cnt = sum(1 for a in self._agents if a["Status"] == "Talking") + len(self._waiting_calls)
        system_status = {
            "Version": "20.0.10.1801 (MOCK)",
            "Activated": True,
            "LicenseActive": True,
            "Support": True,
            "MaintenanceExpiresAt": "2027-12-31T00:00:00Z",
            "CallsActive": active_cnt,
            "MaxSimCalls": 32,
            "ExtensionsRegistered": 8,
            "ExtensionsTotal": 10,
            "MaxUserExtensions": 64,
            "TrunksRegistered": 2,
            "TrunksTotal": 2,
            "DiskUsage": 24,
            "FreeDiskSpace": 58_000_000_000,
            "TotalDiskSpace": 80_000_000_000,
            "HasNotRunningServices": False,
        }
        trunks = [
            {"Number": "10000", "AuthID": "SIP-Telekom-Haupt", "IsOnline": True, "Direction": "Both", "SimultaneousCalls": 20, "OutboundCallerID": "+49 30 55500"},
            {"Number": "10001", "AuthID": "SIP-Backup", "IsOnline": True, "Direction": "Both", "SimultaneousCalls": 10, "OutboundCallerID": "+49 30 55599"},
        ]
        services = [
            {"Name": "3CXPhoneSystem01", "DisplayName": "3CX Call Control Server", "Status": "Running", "MemoryUsed": 92_000_000},
            {"Name": "3CXCfgServ01", "DisplayName": "3CX Configuration Server", "Status": "Running", "MemoryUsed": 38_000_000},
            {"Name": "postgresql", "DisplayName": "3CX Database Server", "Status": "Running", "MemoryUsed": 44_000_000},
        ]
        now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        events = [
            {"Id": 1, "Type": "Info", "Source": "Queue Manager", "Message": "Mock-System aktiv (alle Dienste laufen)", "Params": [], "TimeGenerated": now_iso},
        ]
        return system_status, trunks, services, events


class DataCollector:
    """Runs Fast-Polling (3s) and Slow-Polling (45s) asyncio background tasks."""

    def __init__(
        self,
        settings: Settings,
        token_manager: TokenManager,
        on_update: Callable[[RawPbxData], Awaitable[None]] | None = None,
        on_call_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        is_active_fn: Callable[[], bool] | None = None,
    ) -> None:
        self._settings = settings
        self._token_manager = token_manager
        self._on_update = on_update
        self._on_call_event = on_call_event
        self._is_active_fn = is_active_fn
        self._data = RawPbxData(mock_mode=settings.mock_mode)
        self._mock = MockDataGenerator() if settings.mock_mode else None
        self._tasks: list[asyncio.Task[None]] = []
        self._stop_event = asyncio.Event()
        self._history_supported: bool = True
        self._abandoned_supported: bool = True
        self._call_log_backfilled: bool = False
        self._live_day_utc: str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        self._tracked_waiting: dict[str, dict[str, Any]] = {}
        self._sys_alert_cooldowns: dict[str, float] = {}
        self._last_users_fetch: float = 0.0
        self._last_static_fetch: float = 0.0
        self._backoff_until: float = 0.0

    def invalidate_static_cache(self) -> None:
        """Force the next slow poll to refresh static/config 3CX endpoints immediately."""
        self._last_static_fetch = 0.0

    def clear_backoff(self) -> None:
        """Reset any active 403/429 backoff (e.g. after updating 3CX credentials)."""
        self._backoff_until = 0.0
        self._last_users_fetch = 0.0
        self._last_static_fetch = 0.0

    @property
    def data(self) -> RawPbxData:
        return self._data

    async def start(self) -> None:
        """Start fast and slow polling background loops."""
        self._stop_event.clear()
        # Perform an initial poll immediately so first clients have data right away
        await self.poll_slow_once()
        await self.poll_fast_once()

        self._tasks = [
            asyncio.create_task(self._fast_loop(), name="3cx-fast-poll"),
            asyncio.create_task(self._slow_loop(), name="3cx-slow-poll"),
        ]
        if not self._settings.mock_mode:
            self._tasks.append(
                asyncio.create_task(self._backfill_30_days(), name="3cx-30d-backfill")
            )
        logger.info(
            "DataCollector started (mock_mode=%s, fast=%.1fs, slow=%.1fs)",
            self._settings.mock_mode,
            self._settings.fast_poll_interval_sec,
            self._settings.slow_poll_interval_sec,
        )

    async def stop(self) -> None:
        self._stop_event.set()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def _fast_loop(self) -> None:
        while not self._stop_event.is_set():
            is_active = self._is_active_fn() if self._is_active_fn is not None else True
            interval = (
                self._settings.fast_poll_interval_sec
                if is_active
                else max(self._settings.fast_poll_interval_sec, self._settings.idle_poll_interval_sec)
            )
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                await self.poll_fast_once()

    async def _slow_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._settings.slow_poll_interval_sec,
                )
                break
            except asyncio.TimeoutError:
                await self.poll_slow_once()

    async def poll_fast_once(self, force_users: bool = False) -> None:
        """Fetch live calls, queues, and throttled user presence (or generate mock tick)."""
        t0 = time.monotonic()
        if not self._settings.mock_mode and t0 < self._backoff_until:
            return
        try:
            if self._settings.mock_mode and self._mock is not None:
                active_calls, queues, users = self._mock.step_fast(
                    step_sec=max(1, int(round(self._settings.fast_poll_interval_sec)))
                )
                self._data.active_calls = active_calls
                self._data.queues = queues
                self._data.users = users
                self._data.pbx_connected = True
                self._data.last_fast_poll = datetime.now(timezone.utc)
                self._data.fast_poll_latency_ms = int((time.monotonic() - t0) * 1000)
            else:
                fetch_users = force_users or not self._data.users or (t0 - self._last_users_fetch) >= 15.0
                if fetch_users:
                    active_res, queues_res, users_res = await asyncio.gather(
                        self._token_manager.request_json("GET", "/xapi/v1/ActiveCalls"),
                        self._token_manager.request_json(
                            "GET",
                            "/xapi/v1/Queues",
                            params={"$expand": "Agents"},
                        ),
                        self._token_manager.request_json("GET", "/xapi/v1/Users"),
                    )
                    self._data.users = _extract_odata_list(users_res)
                    self._last_users_fetch = time.monotonic()
                else:
                    active_res, queues_res = await asyncio.gather(
                        self._token_manager.request_json("GET", "/xapi/v1/ActiveCalls"),
                        self._token_manager.request_json(
                            "GET",
                            "/xapi/v1/Queues",
                            params={"$expand": "Agents"},
                        ),
                    )
                self._data.active_calls = _extract_odata_list(active_res)
                self._data.queues = _extract_odata_list(queues_res)
                self._data.pbx_connected = True
                self._data.last_fast_poll = datetime.now(timezone.utc)
                self._data.fast_poll_latency_ms = int((time.monotonic() - t0) * 1000)
                if not self._history_supported:
                    await self._track_live_call_transitions(self._data.active_calls)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (403, 429):
                self._backoff_until = time.monotonic() + 60.0
                logger.warning(
                    "3CX returned HTTP %s — pausing polling for 60s to protect PBX",
                    exc.response.status_code,
                )
            else:
                logger.warning("3CX fast poll failed: %s", exc)
            self._data.pbx_connected = False
        except (httpx.HTTPError, RuntimeError, Exception) as exc:
            logger.warning("3CX fast poll failed: %s", exc)
            self._data.pbx_connected = False

        if self._on_update is not None:
            try:
                await self._on_update(self._data)
            except Exception as exc:  # pragma: no cover - defensive guard
                logger.exception("Error in collector on_update callback: %s", exc)

    async def _track_live_call_transitions(self, active_calls: list[dict[str, Any]]) -> None:
        """Fallback daily counter + persistent call-event recorder when CallHistoryView is unavailable."""
        now_utc = datetime.now(timezone.utc)
        today = now_utc.strftime("%Y-%m-%d")
        if today != self._live_day_utc:
            self._live_day_utc = today
            self._tracked_waiting.clear()
            self._data.call_history_today.clear()
            self._data.abandoned_calls_today.clear()

        queue_names = {
            str(q.get("Number", "")).strip(): str(q.get("Name") or "").strip()
            for q in self._data.queues
        }
        user_names = {
            str(u.get("Number", "")).strip(): str(u.get("DisplayName") or "").strip()
            for u in self._data.users
        }

        current_waiting: dict[str, dict[str, Any]] = {}
        current_talking: dict[str, dict[str, Any]] = {}

        for call in active_calls:
            cid = str(call.get("Id") or call.get("CallId") or "")
            if not cid:
                continue
            status = str(call.get("Status", "")).strip().lower()
            q_num = str(call.get("QueueNumber") or call.get("Queue") or call.get("Callee") or "").strip()
            agent_ext = str(call.get("AgentNumber") or call.get("AnsweredBy") or "").strip()
            if status in {"waiting", "ringing", "routing", "queued"}:
                prev = self._tracked_waiting.get(cid)
                started_mono = prev["started_mono"] if prev else time.monotonic()
                current_waiting[cid] = {
                    "queue": q_num or (prev["queue"] if prev else ""),
                    "started_mono": started_mono,
                }
            elif status in {"talking", "connected", "active"}:
                current_talking[cid] = {"agent_ext": agent_ext}

        for cid, prev in list(self._tracked_waiting.items()):
            if cid in current_waiting:
                continue
            wait_sec = max(1, int(round(time.monotonic() - prev["started_mono"])))
            q_num = prev["queue"]
            q_name = queue_names.get(q_num, f"Queue {q_num}" if q_num else "")
            if cid in current_talking:
                agent_ext = current_talking[cid].get("agent_ext", "")
                agent_name = user_names.get(agent_ext, "")
                self._data.call_history_today.append(
                    {"QueueNumber": q_num, "Status": "Answered", "WaitSeconds": wait_sec}
                )
                if self._on_call_event is not None and q_num:
                    await self._on_call_event(
                        {
                            "event_time": now_utc,
                            "queue_number": q_num,
                            "queue_name": q_name,
                            "outcome": "answered",
                            "wait_seconds": wait_sec,
                            "talk_seconds": 0,
                            "agent_extension": agent_ext,
                            "agent_name": agent_name,
                        }
                    )
            else:
                self._data.abandoned_calls_today.append(
                    {"QueueNumber": q_num, "Status": "Abandoned", "WaitSeconds": wait_sec}
                )
                if self._on_call_event is not None and q_num:
                    await self._on_call_event(
                        {
                            "event_time": now_utc,
                            "queue_number": q_num,
                            "queue_name": q_name,
                            "outcome": "abandoned",
                            "wait_seconds": wait_sec,
                            "talk_seconds": 0,
                            "agent_extension": "",
                            "agent_name": "",
                        }
                    )

        self._tracked_waiting = current_waiting

    async def poll_slow_once(self, force_static: bool = False) -> None:
        """Fetch health stats (every ~90s) and static/config data (every ~10min unless forced)."""
        now_mono = time.monotonic()
        if not self._settings.mock_mode and not force_static and now_mono < self._backoff_until:
            return
        try:
            if self._settings.mock_mode and self._mock is not None:
                answered, abandoned, hourly_seed = self._mock.get_daily_stats()
                sys_st, trunks, services, events = self._mock.get_mock_pbx_health()
                self._data.call_history_today = answered
                self._data.abandoned_calls_today = abandoned
                self._data.mock_hourly_seed = hourly_seed
                self._data.system_status = sys_st
                self._data.trunks = trunks
                self._data.services = services
                self._data.event_logs = events
                self._data.sbcs = [
                    {"DisplayName": "SBC-Filiale-Nord", "HasConnection": True, "Version": "20.0.100", "Security": "TLS", "LocalIPv4": "10.0.10.5", "PublicIP": "203.0.113.10"},
                ]
                self._data.sip_devices = [
                    {"Online": True, "Registrar": {"Vendor": "Yealink", "Model": "T54W", "MAC": "805EC0001122", "IpAddress": "10.0.10.21", "FirmwareVersion": "96.86.0.100", "FirmwareOutdated": False, "FirmwareAvailable": False}},
                ]
                self._data.blocklist_total = 42
                self._data.blocklist_recent = [
                    {"IPAddrMask": "198.51.100.23/32", "AddedBy": "AutoBlacklist", "ExpiresAt": "2027-01-01T00:00:00Z", "Description": "Blacklisted by 3CX"},
                ]
                self._data.blacklist_numbers = [
                    {"CallerId": "+49999000111", "Description": "Spam-Anrufer (Mock)"},
                ]
                self._data.pbx_audit_log = []
                self._data.ring_groups = [
                    {"Number": "850", "Name": "Zentrale Rufgruppe", "IsRegistered": True, "RingStrategy": "RingAll", "RingTime": 60},
                ]
                self._data.groups = [
                    {"Number": "GRP0000", "Name": "Hauptsitz (Mock)", "CurrentGroupHours": "Default", "OverrideHolidays": False},
                ]
                self._data.inbound_rules = [
                    {"RuleName": "Hauptnummer", "Data": "+493055500", "OfficeHoursDestination": {"To": "Queue", "Number": "800"}, "OutOfOfficeHoursDestination": {"To": "VoiceMail", "Number": "800"}},
                ]
                self._data.holidays = [
                    {"Id": 1, "Name": "Neujahr", "Group": "GRP0000", "Day": 1, "Month": 1, "DayEnd": 1, "MonthEnd": 1, "IsRecurrent": True},
                ]
                self._data.backups = [
                    {"FileName": "3CXScheduledBackup.1.zip", "CreationTime": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"), "Size": 365_000_000},
                ]
                self._data.emergency_locations = [
                    {"Id": 1, "Name": "Hauptsitz (Mock)", "Address": "Musterstraße 1, 10115 Berlin", "Location": "10.0.0.0/24"},
                ]
                self._data.last_slow_poll = datetime.now(timezone.utc)
                return

            today_start = (
                datetime.now(timezone.utc)
                .replace(hour=0, minute=0, second=0, microsecond=0)
                .isoformat()
                .replace("+00:00", "Z")
            )

            # Health tier (every slow_poll_interval_sec, e.g. 90s): SystemStatus, Trunks, Services, SBCs, EventLogs
            sys_res, trunks_res, services_res, sbcs_res, events_res = await asyncio.gather(
                self._token_manager.request_json("GET", "/xapi/v1/SystemStatus", timeout=10.0),
                self._token_manager.request_json("GET", "/xapi/v1/Trunks", timeout=10.0),
                self._token_manager.request_json("GET", "/xapi/v1/Services", timeout=10.0),
                self._token_manager.request_json("GET", "/xapi/v1/Sbcs", timeout=10.0),
                self._token_manager.request_json(
                    "GET",
                    "/xapi/v1/EventLogs",
                    params={"$orderby": "TimeGenerated desc", "$top": 20},
                    timeout=10.0,
                ),
                return_exceptions=True,
            )

            for r in (sys_res, trunks_res, services_res, sbcs_res, events_res):
                if isinstance(r, httpx.HTTPStatusError) and r.response.status_code in (403, 429):
                    self._backoff_until = time.monotonic() + 60.0
                    logger.warning("3CX slow poll hit HTTP %s — backing off 60s", r.response.status_code)
                    return

            if isinstance(sys_res, dict):
                self._data.system_status = sys_res
            if not isinstance(trunks_res, Exception):
                self._data.trunks = _extract_odata_list(trunks_res)
            if not isinstance(services_res, Exception):
                self._data.services = _extract_odata_list(services_res)
            if not isinstance(sbcs_res, Exception):
                self._data.sbcs = _extract_odata_list(sbcs_res)
            if not isinstance(events_res, Exception):
                self._data.event_logs = _extract_odata_list(events_res)

            # Static/Config tier (every static_poll_interval_sec, e.g. 600s = 10min, or when invalidated)
            static_due = force_static or self._last_static_fetch == 0.0 or (
                (time.monotonic() - self._last_static_fetch) >= max(60, self._settings.static_poll_interval_sec)
            )
            if static_due:
                (
                    devices_res,
                    blocklist_res,
                    blacknums_res,
                    audit_res,
                    rg_res,
                    groups_res,
                    inbound_res,
                    holidays_res,
                    backups_res,
                    emergency_res,
                ) = await asyncio.gather(
                    self._token_manager.request_json("GET", "/xapi/v1/SipDevices", timeout=12.0),
                    self._token_manager.request_json(
                        "GET",
                        "/xapi/v1/Blocklist",
                        params={"$orderby": "Id desc", "$top": 50, "$count": "true"},
                        timeout=12.0,
                    ),
                    self._token_manager.request_json("GET", "/xapi/v1/BlackListNumbers", timeout=10.0),
                    self._token_manager.request_json(
                        "GET",
                        "/xapi/v1/ReportAuditLog/Pbx.GetAuditLogData()",
                        params={"$top": 50},
                        timeout=12.0,
                    ),
                    self._token_manager.request_json("GET", "/xapi/v1/RingGroups", timeout=10.0),
                    self._token_manager.request_json("GET", "/xapi/v1/Groups", timeout=10.0),
                    self._token_manager.request_json("GET", "/xapi/v1/InboundRules", timeout=12.0),
                    self._token_manager.request_json("GET", "/xapi/v1/Holidays", timeout=10.0),
                    self._token_manager.request_json("GET", "/xapi/v1/Backups", timeout=10.0),
                    self._token_manager.request_json("GET", "/xapi/v1/EmergencyGeoLocations", timeout=10.0),
                    return_exceptions=True,
                )

                if not isinstance(devices_res, Exception):
                    self._data.sip_devices = _extract_odata_list(devices_res)
                if isinstance(blocklist_res, dict):
                    self._data.blocklist_recent = _extract_odata_list(blocklist_res)
                    self._data.blocklist_total = int(
                        blocklist_res.get("@odata.count") or len(self._data.blocklist_recent)
                    )
                if not isinstance(blacknums_res, Exception):
                    self._data.blacklist_numbers = _extract_odata_list(blacknums_res)
                if not isinstance(audit_res, Exception):
                    self._data.pbx_audit_log = _extract_odata_list(audit_res)
                if not isinstance(rg_res, Exception):
                    self._data.ring_groups = _extract_odata_list(rg_res)
                if not isinstance(groups_res, Exception):
                    self._data.groups = _extract_odata_list(groups_res)
                if not isinstance(inbound_res, Exception):
                    self._data.inbound_rules = _extract_odata_list(inbound_res)
                if not isinstance(holidays_res, Exception):
                    self._data.holidays = _extract_odata_list(holidays_res)
                if not isinstance(backups_res, Exception):
                    self._data.backups = _extract_odata_list(backups_res)
                if not isinstance(emergency_res, Exception):
                    self._data.emergency_locations = _extract_odata_list(emergency_res)
                self._last_static_fetch = time.monotonic()

            await self._check_system_health_alerts()

            # Sync today's 3CX V20 ReportCallLogData (30-day backfill runs in its own background task)
            if self._history_supported:
                try:
                    await self._sync_report_call_log_day(datetime.now(timezone.utc))
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code in (403, 404):
                        self._history_supported = False
                        logger.info(
                            "3CX ReportCallLogData returned %s — switching to live call-transition tracker",
                            exc.response.status_code,
                        )
                    else:
                        logger.warning("3CX ReportCallLogData poll failed: %s", exc)
                except Exception as exc:
                    logger.warning("3CX ReportCallLogData poll failed: %s", exc)

            self._data.last_slow_poll = datetime.now(timezone.utc)
        except (httpx.HTTPError, RuntimeError, Exception) as exc:
            logger.warning("3CX slow poll failed: %s", exc)

    async def _check_system_health_alerts(self) -> None:
        """Fire optional 24/7 IT-Health webhook on SBC/Trunk/Service/Disk/Backup issues."""
        webhook_url = self._settings.system_alert_webhook_url.strip()
        if not webhook_url:
            return

        now_mono = time.monotonic()
        cooldown = max(60, self._settings.system_alert_cooldown_sec)
        findings: list[tuple[str, str]] = []

        for sbc in self._data.sbcs:
            if not bool(sbc.get("HasConnection", True)):
                name = str(sbc.get("DisplayName") or sbc.get("Name") or "SBC")
                findings.append((f"sbc_offline:{name}", f"SBC offline: {name}"))

        for tr in self._data.trunks:
            if not bool(tr.get("IsOnline", True)):
                name = str(tr.get("AuthID") or tr.get("Number") or "Trunk")
                findings.append((f"trunk_offline:{name}", f"SIP-Trunk offline: {name}"))

        for svc in self._data.services:
            if str(svc.get("Status") or "Running") != "Running":
                name = str(svc.get("DisplayName") or svc.get("Name") or "Service")
                findings.append((f"svc_down:{name}", f"3CX-Dienst gestoppt: {name}"))

        disk_pct = int((self._data.system_status or {}).get("DiskUsage") or 0)
        if disk_pct >= 85:
            findings.append(("disk_high", f"3CX Festplatte kritisch: {disk_pct}% belegt"))

        if self._data.backups:
            latest_dt: datetime | None = None
            for b in self._data.backups:
                raw_ts = str(b.get("CreationTime") or "")
                try:
                    dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                    if latest_dt is None or dt > latest_dt:
                        latest_dt = dt
                except ValueError:
                    continue
            if latest_dt is not None:
                age_hours = (datetime.now(timezone.utc) - latest_dt.astimezone(timezone.utc)).total_seconds() / 3600.0
                if age_hours > self._settings.backup_max_age_hours:
                    findings.append(
                        ("backup_old", f"Letztes 3CX-Backup ist {int(age_hours)}h alt (Limit {self._settings.backup_max_age_hours}h)")
                    )

        due_msgs: list[str] = []
        for key, msg in findings:
            if now_mono - self._sys_alert_cooldowns.get(key, 0.0) >= cooldown:
                self._sys_alert_cooldowns[key] = now_mono
                due_msgs.append(msg)

        if not due_msgs:
            return

        payload = {
            "title": "SwitchBoard IT-Health Alert (3CX V20)",
            "text": "\n".join(f"- {m}" for m in due_msgs),
            "alerts": due_msgs,
            "timestamp": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        }
        try:
            resp = await self._token_manager._client.post(webhook_url, json=payload, timeout=5.0)
            resp.raise_for_status()
            logger.info("IT-Health webhook sent (%d findings)", len(due_msgs))
        except Exception as exc:
            logger.warning("IT-Health webhook failed: %s", exc)

    async def _backfill_30_days(self) -> None:
        """Backfill the last 30 days day-by-day in the background without truncating rows."""
        now_utc = datetime.now(timezone.utc)
        total_imported = 0
        for days_ago in range(1, 31):
            if self._stop_event.is_set() or not self._history_supported:
                return
            day_dt = now_utc - timedelta(days=days_ago)
            try:
                cnt = await self._sync_report_call_log_day(day_dt, update_today=False)
                total_imported += cnt
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (403, 404):
                    self._history_supported = False
                    return
                logger.warning("3CX backfill failed for %s: %s", day_dt.strftime("%Y-%m-%d"), exc)
            except Exception as exc:
                logger.warning("3CX backfill failed for %s: %s", day_dt.strftime("%Y-%m-%d"), exc)
            await asyncio.sleep(0.25)
        self._call_log_backfilled = True
        logger.info("3CX 30-day backfill complete: %d queue call events synced", total_imported)

    async def _sync_report_call_log_day(
        self, day_dt: datetime, update_today: bool = True
    ) -> int:
        """Fetch all anonymized Queue call records for a single UTC day without row truncation."""
        day_start = day_dt.astimezone(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        day_end = day_start.replace(hour=23, minute=59, second=59)
        period_from = day_start.isoformat().replace("+00:00", "Z")
        period_to = day_end.isoformat().replace("+00:00", "Z")
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        now_utc = datetime.now(timezone.utc)

        path = (
            "/xapi/v1/ReportCallLogData/Pbx.GetCallLogData("
            f"periodFrom={period_from},periodTo={period_to},"
            "sourceType=0,sourceFilter='',destinationType=0,destinationFilter='',"
            "callsType=0,callTimeFilterType=0,callTimeFilterFrom='0:00:0',"
            "callTimeFilterTo='0:00:0',hidePcalls=true)"
        )

        all_rows: list[dict[str, Any]] = []
        page_size = 500
        for page in range(30):  # up to 15,000 raw rows per single day
            res = await self._token_manager.request_json(
                "GET",
                path,
                params={"$top": page_size, "$skip": page * page_size},
                timeout=20.0,
            )
            batch = _extract_odata_list(res)
            all_rows.extend(batch)
            if len(batch) < page_size:
                break

        # Group rows by MainCallHistoryId so Queue segments match their answering Extension row
        by_main_id: dict[str, list[dict[str, Any]]] = {}
        for row in all_rows:
            mid = str(row.get("MainCallHistoryId") or row.get("CallHistoryId") or row.get("CdrId") or "")
            if mid:
                by_main_id.setdefault(mid, []).append(row)

        today_answered: list[dict[str, Any]] = []
        today_abandoned: list[dict[str, Any]] = []
        imported = 0

        for mid, group_rows in by_main_id.items():
            queue_rows = [
                r for r in group_rows
                if str(r.get("CallType") or "").strip().lower() == "queue"
                or "queue" in str(r.get("Direction") or "").strip().lower()
            ]
            if not queue_rows:
                continue

            q_row = queue_rows[0]
            q_num = str(q_row.get("DestinationDn") or "").strip()
            if not q_num:
                continue
            q_name_raw = str(q_row.get("DestinationDisplayName") or "").strip()
            q_name = re.sub(rf"\s*\({re.escape(q_num)}\)\s*$", "", q_name_raw) or f"Queue {q_num}"

            # Find answering sibling row (internal Extension first, then External forwarding)
            ans_ext_row = next(
                (
                    r for r in group_rows
                    if str(r.get("CallType") or "").strip().lower() == "extension"
                    and (str(r.get("Status") or "").strip().lower() == "answered" or bool(r.get("Answered")))
                ),
                None,
            )
            ans_any_row = ans_ext_row or next(
                (
                    r for r in group_rows
                    if r is not q_row
                    and (str(r.get("Status") or "").strip().lower() == "answered" or bool(r.get("Answered")))
                ),
                None,
            )

            is_answered = ans_any_row is not None or str(q_row.get("Status") or "").strip().lower() == "answered"
            # Queue segment TalkingDuration + RingingDuration is the real wait time in queue
            wait_sec = _parse_iso_sec(q_row.get("TalkingDuration")) + _parse_iso_sec(q_row.get("RingingDuration"))
            talk_sec = _parse_iso_sec(ans_any_row.get("TalkingDuration")) if ans_any_row else 0

            agent_ext = ""
            agent_name = ""
            if ans_ext_row is not None:
                agent_ext = str(ans_ext_row.get("DestinationDn") or "").strip()
                raw_aname = str(ans_ext_row.get("DestinationDisplayName") or "").strip()
                agent_name = re.sub(rf"\s*\({re.escape(agent_ext)}\)\s*$", "", raw_aname) or f"Agent {agent_ext}"

            start_raw = str(q_row.get("StartTime") or "")
            try:
                ev_dt = datetime.fromisoformat(start_raw.replace("Z", "+00:00"))
            except ValueError:
                ev_dt = now_utc

            cdr_id = str(q_row.get("CdrId") or mid).strip() or None

            if ev_dt.astimezone(timezone.utc).strftime("%Y-%m-%d") == today_str:
                if is_answered:
                    today_answered.append(
                        {"QueueNumber": q_num, "Status": "Answered", "WaitSeconds": wait_sec}
                    )
                else:
                    today_abandoned.append(
                        {"QueueNumber": q_num, "Status": "Abandoned", "WaitSeconds": wait_sec}
                    )

            if self._on_call_event is not None:
                await self._on_call_event(
                    {
                        "external_id": cdr_id,
                        "event_time": ev_dt,
                        "queue_number": q_num,
                        "queue_name": q_name,
                        "outcome": "answered" if is_answered else "abandoned",
                        "wait_seconds": wait_sec,
                        "talk_seconds": talk_sec,
                        "agent_extension": agent_ext,
                        "agent_name": agent_name,
                    }
                )
                imported += 1

        if update_today:
            self._data.call_history_today = today_answered
            self._data.abandoned_calls_today = today_abandoned
        return imported


def _extract_odata_list(payload: Any) -> list[dict[str, Any]]:
    """Extract list from OData {'value': [...]} or plain JSON array."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        val = payload.get("value")
        if isinstance(val, list):
            return [item for item in val if isinstance(item, dict)]
    return []


_ISO_DUR_RE = re.compile(
    r"^P(?:(?P<d>\d+)D)?(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?)?$"
)


def _parse_iso_sec(val: Any) -> int:
    if val is None:
        return 0
    if isinstance(val, (int, float)):
        return max(0, int(round(val)))
    m = _ISO_DUR_RE.match(str(val).strip())
    if not m:
        return 0
    return int(round(
        int(m.group("d") or 0) * 86400
        + int(m.group("h") or 0) * 3600
        + int(m.group("m") or 0) * 60
        + float(m.group("s") or 0)
    ))
