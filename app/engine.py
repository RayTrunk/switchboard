"""State & KPI Engine: normalizes 3CX data, evaluates alerts, triggers webhooks."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from app.collector import RawPbxData
from app.database import Database
from app.models import (
    AgentState,
    AgentStatus,
    AlertItem,
    AlertLevel,
    BoardRecord,
    HourlyPoint,
    QueueState,
    SummaryKPIs,
    WallboardState,
)

logger = logging.getLogger(__name__)

ISO_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+(?:\.\d+)?)S)?)?$"
)


def parse_duration_seconds(value: Any) -> int:
    """Parse integer/float seconds, HH:MM:SS, or ISO-8601 duration (e.g. PT42S)."""
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(round(value)))
    text = str(value).strip()
    if not text:
        return 0
    if text.isdigit():
        return int(text)
    if ":" in text:
        parts = text.split(":")
        try:
            if len(parts) == 3:
                return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(float(parts[2]))
            if len(parts) == 2:
                return int(parts[0]) * 60 + int(float(parts[1]))
        except ValueError:
            return 0
    match = ISO_DURATION_RE.match(text)
    if match:
        days = int(match.group("days") or 0)
        hours = int(match.group("hours") or 0)
        minutes = int(match.group("minutes") or 0)
        seconds = float(match.group("seconds") or 0)
        return int(round(days * 86400 + hours * 3600 + minutes * 60 + seconds))
    try:
        return max(0, int(round(float(text))))
    except ValueError:
        return 0


def normalize_agent_status(raw_status: str, in_call: bool = False) -> tuple[AgentStatus, str]:
    """Map 3CX presence / call states to normalized status + German label."""
    if in_call:
        return "in_call", "Im Gespräch"
    status = (raw_status or "").strip().lower()
    if status in {"talking", "connected", "dialing", "ringing", "in_call", "oncall", "busy"}:
        return "in_call", "Im Gespräch"
    if status in {"available", "online", "ready", "free"}:
        return "available", "Verfügbar"
    return "away", "Abwesend / Pause"


def _max_alert_level(a: AlertLevel, b: AlertLevel) -> AlertLevel:
    order = {"ok": 0, "warning": 1, "critical": 2}
    return a if order[a] >= order[b] else b


class StateEngine:
    """Builds per-board WallboardState objects, saves snapshots, and fires webhooks."""

    def __init__(self, db: Database, http_client: httpx.AsyncClient) -> None:
        self._db = db
        self._http_client = http_client
        # Cooldown tracker: (board_slug, alert_code, queue) -> last monotonic timestamp
        self._webhook_cooldowns: dict[tuple[str, str, str], float] = {}
        self._last_snapshot_write: dict[str, float] = {}

    async def build_board_state(
        self, board: BoardRecord, raw: RawPbxData
    ) -> WallboardState:
        """Compute full WallboardState for a specific board configuration."""
        now_utc = datetime.now(timezone.utc)
        updated_at = now_utc.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        today_str = now_utc.strftime("%Y-%m-%d")

        allowed_queues = set(board.queue_numbers)
        queues_raw = raw.queues
        if allowed_queues:
            queues_raw = [
                q for q in queues_raw if str(q.get("Number", "")) in allowed_queues
            ]

        queue_numbers_in_scope = {str(q.get("Number", "")) for q in queues_raw if q.get("Number")}

        # Index users by extension
        users_by_ext: dict[str, dict[str, Any]] = {}
        for user in raw.users:
            ext = str(user.get("Number") or user.get("Extension") or "").strip()
            if ext:
                users_by_ext[ext] = user

        # Parse active calls into waiting vs talking per queue & active agent extensions
        waiting_by_queue: dict[str, list[int]] = {q: [] for q in queue_numbers_in_scope}
        active_by_queue: dict[str, int] = {q: 0 for q in queue_numbers_in_scope}
        active_agent_durations: dict[str, int] = {}

        for call in raw.active_calls:
            q_num = str(
                call.get("QueueNumber")
                or call.get("Queue")
                or call.get("Callee")
                or ""
            ).strip()
            status = str(call.get("Status", "")).strip().lower()
            agent_ext = str(
                call.get("AgentNumber")
                or call.get("AnsweredBy")
                or ""
            ).strip()

            if status in {"waiting", "ringing", "routing", "queued"}:
                wait_sec = parse_duration_seconds(
                    call.get("WaitSeconds")
                    or call.get("WaitingTime")
                    or call.get("Duration")
                )
                if not queue_numbers_in_scope or q_num in queue_numbers_in_scope:
                    waiting_by_queue.setdefault(q_num, []).append(wait_sec)
            elif status in {"talking", "connected", "active"}:
                dur_sec = parse_duration_seconds(
                    call.get("DurationSeconds")
                    or call.get("Duration")
                    or call.get("TalkingDuration")
                )
                if agent_ext:
                    active_agent_durations[agent_ext] = max(
                        active_agent_durations.get(agent_ext, 0), dur_sec
                    )
                if not queue_numbers_in_scope or q_num in queue_numbers_in_scope:
                    active_by_queue[q_num] = active_by_queue.get(q_num, 0) + 1

        # Parse daily history per queue
        answered_waits: dict[str, list[int]] = {q: [] for q in queue_numbers_in_scope}
        abandoned_counts: dict[str, int] = {q: 0 for q in queue_numbers_in_scope}

        for row in raw.call_history_today:
            q_num = str(
                row.get("QueueNumber") or row.get("DstDn") or row.get("Queue") or ""
            ).strip()
            if queue_numbers_in_scope and q_num not in queue_numbers_in_scope:
                continue
            status = str(row.get("Status") or row.get("SegmentActionId") or "answered").lower()
            if "abandon" in status or "miss" in status:
                abandoned_counts[q_num] = abandoned_counts.get(q_num, 0) + 1
            else:
                wait_sec = parse_duration_seconds(
                    row.get("WaitSeconds")
                    or row.get("RingingDuration")
                    or row.get("QueueWaitTime")
                )
                answered_waits.setdefault(q_num, []).append(wait_sec)

        for row in raw.abandoned_calls_today:
            q_num = str(
                row.get("QueueNumber") or row.get("QueueDn") or row.get("Queue") or ""
            ).strip()
            if queue_numbers_in_scope and q_num not in queue_numbers_in_scope:
                continue
            abandoned_counts[q_num] = abandoned_counts.get(q_num, 0) + 1

        # Build deduplicated agent list across queues in scope
        agents_map: dict[str, AgentState] = {}
        queue_available_agents: dict[str, int] = {q: 0 for q in queue_numbers_in_scope}

        for q in queues_raw:
            q_num = str(q.get("Number", "")).strip()
            q_agents = q.get("Agents") or []
            for qa in q_agents:
                ext = str(qa.get("Number") or qa.get("Extension") or "").strip()
                if not ext:
                    continue
                user_info = users_by_ext.get(ext, {})
                name = (
                    str(user_info.get("DisplayName") or "").strip()
                    or f"{user_info.get('FirstName', '')} {user_info.get('LastName', '')}".strip()
                    or str(qa.get("Name") or f"Agent {ext}")
                )
                if "QueueStatus" in user_info:
                    logged_in = str(user_info.get("QueueStatus", "")).strip().lower() == "loggedin"
                else:
                    logged_in = bool(qa.get("LoggedIn", True))
                raw_presence = str(
                    user_info.get("CurrentProfileName")
                    or user_info.get("Status")
                    or ("Available" if logged_in else "Away")
                )
                in_call_sec = active_agent_durations.get(
                    ext, parse_duration_seconds(user_info.get("InCallSeconds"))
                )
                status_code, status_label = normalize_agent_status(
                    raw_presence, in_call=in_call_sec > 0
                )
                if not logged_in and status_code == "available":
                    status_code, status_label = "away", "Abgemeldet"

                if ext not in agents_map:
                    agents_map[ext] = AgentState(
                        extension=ext,
                        name=name,
                        status=status_code,
                        status_label=status_label,
                        queues=[q_num] if q_num else [],
                        logged_in=logged_in,
                        in_call_seconds=in_call_sec,
                    )
                elif q_num and q_num not in agents_map[ext].queues:
                    agents_map[ext].queues.append(q_num)

                if status_code == "available" and logged_in and q_num:
                    queue_available_agents[q_num] = queue_available_agents.get(q_num, 0) + 1

        # Build QueueState list & evaluate alerts
        queue_states: list[QueueState] = []
        alerts: list[AlertItem] = []
        overall_alert: AlertLevel = "ok"
        all_answered_waits: list[int] = []
        total_abandoned = 0

        for q in queues_raw:
            q_num = str(q.get("Number", "")).strip()
            q_name = str(q.get("Name") or f"Queue {q_num}").strip()
            waits_now = waiting_by_queue.get(q_num, [])
            waiting_cnt = len(waits_now)
            longest_wait = max(waits_now) if waits_now else 0
            active_cnt = active_by_queue.get(q_num, 0)

            q_ans_waits = answered_waits.get(q_num, [])
            q_answered = len(q_ans_waits)
            q_abandoned = abandoned_counts.get(q_num, 0)
            all_answered_waits.extend(q_ans_waits)
            total_abandoned += q_abandoned

            q_total = q_answered + q_abandoned
            q_avg_wait = int(round(sum(q_ans_waits) / q_answered)) if q_answered > 0 else 0
            q_abandon_pct = round((q_abandoned / q_total) * 100.0, 1) if q_total > 0 else 0.0
            q_sla_met = sum(1 for w in q_ans_waits if w <= board.sla_target_sec)
            q_sla_pct = round((q_sla_met / q_total) * 100.0, 1) if q_total > 0 else 100.0

            q_alert: AlertLevel = "ok"
            if longest_wait >= board.wait_crit_sec:
                q_alert = "critical"
                alerts.append(
                    AlertItem(
                        code="wait_time_critical",
                        level="critical",
                        queue=q_num,
                        message=f"Kritische Wartezeit in {q_name} ({q_num}): {longest_wait}s (Limit {board.wait_crit_sec}s)",
                    )
                )
            elif longest_wait >= board.wait_warn_sec:
                q_alert = _max_alert_level(q_alert, "warning")
                alerts.append(
                    AlertItem(
                        code="wait_time_warning",
                        level="warning",
                        queue=q_num,
                        message=f"Erhöhte Wartezeit in {q_name} ({q_num}): {longest_wait}s (Limit {board.wait_warn_sec}s)",
                    )
                )

            if waiting_cnt >= board.queue_len_crit:
                q_alert = "critical"
                alerts.append(
                    AlertItem(
                        code="queue_length_critical",
                        level="critical",
                        queue=q_num,
                        message=f"Kritische Warteschlange in {q_name} ({q_num}): {waiting_cnt} Wartende (Limit {board.queue_len_crit})",
                    )
                )
            elif waiting_cnt >= board.queue_len_warn:
                q_alert = _max_alert_level(q_alert, "warning")
                alerts.append(
                    AlertItem(
                        code="queue_length_warning",
                        level="warning",
                        queue=q_num,
                        message=f"Viele Wartende in {q_name} ({q_num}): {waiting_cnt} Wartende (Limit {board.queue_len_warn})",
                    )
                )

            overall_alert = _max_alert_level(overall_alert, q_alert)
            queue_states.append(
                QueueState(
                    number=q_num,
                    name=q_name,
                    waiting_calls=waiting_cnt,
                    longest_wait_seconds=longest_wait,
                    active_calls=active_cnt,
                    available_agents=queue_available_agents.get(q_num, 0),
                    answered_today=q_answered,
                    abandoned_today=q_abandoned,
                    avg_wait_seconds_today=q_avg_wait,
                    abandon_rate_pct=q_abandon_pct,
                    sla_pct=q_sla_pct,
                    alert_level=q_alert,
                )
            )

        # Sort agents: in_call first, then available, then away
        status_rank = {"available": 0, "in_call": 1, "away": 2}
        agents_sorted = sorted(
            agents_map.values(),
            key=lambda a: (status_rank.get(a.status, 3), a.name.lower()),
        )

        # Summary KPIs
        total_waiting = sum(q.waiting_calls for q in queue_states)
        overall_longest_wait = max((q.longest_wait_seconds for q in queue_states), default=0)
        total_active = sum(q.active_calls for q in queue_states)
        total_answered = len(all_answered_waits)
        total_calls = total_answered + total_abandoned
        overall_avg_wait = (
            int(round(sum(all_answered_waits) / total_answered))
            if total_answered > 0
            else 0
        )
        overall_abandon_pct = (
            round((total_abandoned / total_calls) * 100.0, 1) if total_calls > 0 else 0.0
        )
        overall_sla_met = sum(1 for w in all_answered_waits if w <= board.sla_target_sec)
        overall_sla_pct = (
            round((overall_sla_met / total_calls) * 100.0, 1) if total_calls > 0 else 100.0
        )

        summary = SummaryKPIs(
            waiting_calls=total_waiting,
            longest_wait_seconds=overall_longest_wait,
            active_calls=total_active,
            available_agents=sum(1 for a in agents_sorted if a.status == "available"),
            busy_agents=sum(1 for a in agents_sorted if a.status == "in_call"),
            away_agents=sum(1 for a in agents_sorted if a.status == "away"),
            total_agents=len(agents_sorted),
            answered_today=total_answered,
            abandoned_today=total_abandoned,
            avg_wait_seconds_today=overall_avg_wait,
            abandon_rate_pct=overall_abandon_pct,
            sla_pct=overall_sla_pct,
        )

        # Persist hourly snapshot periodically (every 30s per board)
        hourly_trend = await self._sync_hourly_snapshots(
            board=board,
            raw=raw,
            summary=summary,
            today_str=today_str,
            current_hour=now_utc.hour,
            queue_numbers_in_scope=queue_numbers_in_scope,
        )

        # Fire webhooks asynchronously with cooldown
        if board.webhook_url and alerts:
            await self._maybe_trigger_webhooks(board, alerts, summary)

        return WallboardState(
            board_slug=board.slug,
            board_name=board.name,
            updated_at=updated_at,
            pbx_connected=raw.pbx_connected,
            mock_mode=raw.mock_mode,
            alert_level=overall_alert,
            alerts=alerts,
            summary=summary,
            queues=queue_states,
            agents=agents_sorted,
            hourly_trend=hourly_trend,
            thresholds=board.thresholds,
        )

    async def _sync_hourly_snapshots(
        self,
        board: BoardRecord,
        raw: RawPbxData,
        summary: SummaryKPIs,
        today_str: str,
        current_hour: int,
        queue_numbers_in_scope: set[str],
    ) -> list[HourlyPoint]:
        now_mono = time.monotonic()
        last_write = self._last_snapshot_write.get(board.slug, 0.0)
        if now_mono - last_write >= 30.0:
            self._last_snapshot_write[board.slug] = now_mono
            # Seed earlier hours in mock mode if DB has no snapshots yet
            existing = await self._db.get_hourly_snapshots(board.slug, today_str)
            if not existing and raw.mock_mode and raw.mock_hourly_seed:
                agg_by_hour: dict[int, dict[str, float]] = {}
                for q_num, points in raw.mock_hourly_seed.items():
                    if queue_numbers_in_scope and q_num not in queue_numbers_in_scope:
                        continue
                    for pt in points:
                        h = int(pt["hour"])
                        entry = agg_by_hour.setdefault(
                            h, {"answered": 0, "abandoned": 0, "wait_sum": 0.0, "sla_sum": 0.0, "cnt": 0}
                        )
                        entry["answered"] += pt["answered"]
                        entry["abandoned"] += pt["abandoned"]
                        entry["wait_sum"] += pt["avg_wait_seconds"]
                        entry["sla_sum"] += pt["sla_pct"]
                        entry["cnt"] += 1
                for h, entry in sorted(agg_by_hour.items()):
                    cnt = max(1, entry["cnt"])
                    await self._db.upsert_hourly_snapshot(
                        board_slug=board.slug,
                        snapshot_date=today_str,
                        hour=h,
                        answered=int(entry["answered"]),
                        abandoned=int(entry["abandoned"]),
                        avg_wait_seconds=entry["wait_sum"] / cnt,
                        sla_pct=entry["sla_sum"] / cnt,
                        waiting_peak=summary.waiting_calls if h == current_hour else 0,
                    )
            else:
                await self._db.upsert_hourly_snapshot(
                    board_slug=board.slug,
                    snapshot_date=today_str,
                    hour=current_hour,
                    answered=summary.answered_today,
                    abandoned=summary.abandoned_today,
                    avg_wait_seconds=float(summary.avg_wait_seconds_today),
                    sla_pct=summary.sla_pct,
                    waiting_peak=summary.waiting_calls,
                )

        return await self._db.get_hourly_snapshots(board.slug, today_str)

    async def _maybe_trigger_webhooks(
        self,
        board: BoardRecord,
        alerts: list[AlertItem],
        summary: SummaryKPIs,
    ) -> None:
        now_mono = time.monotonic()
        due_alerts: list[AlertItem] = []
        for alert in alerts:
            key = (board.slug, alert.code, alert.queue or "*")
            last_sent = self._webhook_cooldowns.get(key, 0.0)
            if now_mono - last_sent >= board.webhook_cooldown_sec:
                self._webhook_cooldowns[key] = now_mono
                due_alerts.append(alert)

        if not due_alerts:
            return

        payload = {
            "title": f"3CX Wallboard Alert: {board.name}",
            "text": "\n".join(f"[{a.level.upper()}] {a.message}" for a in due_alerts),
            "board_slug": board.slug,
            "board_name": board.name,
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "alerts": [a.model_dump() for a in due_alerts],
            "summary": summary.model_dump(),
        }
        asyncio.create_task(self._post_webhook(board.webhook_url, payload))

    async def _post_webhook(self, url: str, payload: dict[str, Any]) -> None:
        try:
            resp = await self._http_client.post(url, json=payload, timeout=5.0)
            resp.raise_for_status()
            logger.info("Webhook alert sent to %s (status=%s)", url, resp.status_code)
        except Exception as exc:
            logger.warning("Webhook delivery failed (%s): %s", url, exc)
