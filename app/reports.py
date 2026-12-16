"""Reporting helpers: Excel-ready CSV export, mock seeding, and webhook scheduler."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from app.database import Database
from app.models import ReportScheduleRecord
from app.security import sanitize_csv_cell

logger = logging.getLogger(__name__)


def _local_now() -> datetime:
    try:
        return datetime.now(ZoneInfo("Europe/Berlin"))
    except ZoneInfoNotFoundError:
        return datetime.now(timezone.utc)


def build_queue_report_csv(overview: dict[str, Any]) -> str:
    """Build UTF-8 BOM semicolon-delimited CSV (Excel DE compatible, queue-only)."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")

    writer.writerow(["3CX V20 Wallboard - Queue-Auswertung (anonymisiert)"])
    writer.writerow(["Zeitraum", f"{overview['date_from']} bis {overview['date_to']}"])
    writer.writerow(["Queue-Filter", sanitize_csv_cell(overview.get("queue_filter") or "Alle Queues")])
    writer.writerow([])

    writer.writerow(["Queue-Nr", "Queue-Name", "Gesamt", "Angenommen", "Abgebrochen", "Abbruchquote (%)", "Ø Wartezeit (s)", "Max Wartezeit (s)", "SLA (%)"])
    for q in overview.get("queues", []):
        writer.writerow([
            sanitize_csv_cell(q["queue_number"]),
            sanitize_csv_cell(q["queue_name"]),
            q["total_calls"],
            q["answered"],
            q["abandoned"],
            f"{q['abandon_rate_pct']:.1f}".replace(".", ","),
            q["avg_wait_seconds"],
            q["max_wait_seconds"],
            f"{q['sla_pct']:.1f}".replace(".", ","),
        ])

    writer.writerow([])
    writer.writerow(["Tagesverlauf"])
    writer.writerow(["Datum", "Gesamt", "Angenommen", "Abgebrochen", "Ø Wartezeit (s)", "SLA (%)"])
    for d in overview.get("daily", []):
        writer.writerow([
            d["date"],
            d["total_calls"],
            d["answered"],
            d["abandoned"],
            d["avg_wait_seconds"],
            f"{d['sla_pct']:.1f}".replace(".", ","),
        ])

    return "\ufeff" + buf.getvalue()


async def seed_mock_call_events_if_empty(db: Database) -> None:
    """Seed 7 days of realistic call events in MOCK_MODE when DB has no events yet."""
    if await db.count_call_events() > 0:
        return

    rng = random.Random(42)
    queues = [
        ("800", "Support DE"),
        ("801", "Vertrieb"),
        ("802", "VIP Hotline"),
    ]
    agents = [
        ("101", "Anna Weber"),
        ("102", "Lukas Meyer"),
        ("103", "Sofia Fischer"),
        ("104", "Jonas Becker"),
        ("105", "Mia Hoffmann"),
    ]
    now = datetime.now(timezone.utc)
    for day_offset in range(6, -1, -1):
        day_dt = now - timedelta(days=day_offset)
        for hour in range(8, 18):
            if day_offset == 0 and hour > now.hour:
                continue
            # Higher volume mid-morning and early afternoon
            peak_mult = 2 if hour in (9, 10, 11, 14, 15) else 1
            for q_num, q_name in queues:
                count = rng.randint(2 * peak_mult, 5 * peak_mult)
                for _ in range(count):
                    abandoned = rng.random() < 0.08
                    wait_sec = rng.randint(35, 110) if abandoned else max(3, int(rng.gauss(22, 12)))
                    talk_sec = 0 if abandoned else rng.randint(45, 360)
                    ext, name = ("", "") if abandoned else rng.choice(agents)
                    ev_dt = day_dt.replace(hour=hour, minute=rng.randint(0, 59), second=rng.randint(0, 59))
                    await db.insert_call_event(
                        event_time=ev_dt,
                        queue_number=q_num,
                        queue_name=q_name,
                        outcome="abandoned" if abandoned else "answered",
                        wait_seconds=wait_sec,
                        talk_seconds=talk_sec,
                        sla_target_sec=30,
                        agent_extension=ext,
                        agent_name=name,
                    )
    logger.info("Seeded 7 days of mock queue_call_events for reporting preview.")


class ReportScheduler:
    """Background asyncio scheduler for automated daily/weekly webhook reports."""

    def __init__(self, db: Database, http_client: httpx.AsyncClient) -> None:
        self._db = db
        self._http_client = http_client
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    async def start(self) -> None:
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="report-scheduler")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=60.0)
                break
            except asyncio.TimeoutError:
                await self._check_due_schedules()

    async def _check_due_schedules(self) -> None:
        now_local = _local_now()
        hhmm = now_local.strftime("%H:%M")
        today_str = now_local.strftime("%Y-%m-%d")

        try:
            schedules = await self._db.list_report_schedules()
        except Exception as exc:
            logger.warning("Failed to list report schedules: %s", exc)
            return

        for sched in schedules:
            if not sched.enabled:
                continue
            if sched.send_time != hhmm:
                continue
            if sched.frequency == "weekly" and now_local.weekday() != sched.weekday:
                continue
            if sched.last_sent_at and sched.last_sent_at.startswith(today_str):
                continue
            try:
                await self.send_schedule(sched)
            except Exception as exc:
                logger.warning("Scheduled report '%s' failed: %s", sched.name, exc)

    async def send_schedule(self, sched: ReportScheduleRecord) -> dict[str, Any]:
        """Build queue-only report payload and POST it to sched.webhook_url."""
        now_local = _local_now()
        date_to = now_local.strftime("%Y-%m-%d")
        if sched.frequency == "weekly":
            date_from = (now_local - timedelta(days=6)).strftime("%Y-%m-%d")
            period_label = f"Wochenbericht ({date_from} bis {date_to})"
        else:
            date_from = date_to
            period_label = f"Tagesbericht ({date_to})"

        queue_filter = sched.queue_numbers[0] if len(sched.queue_numbers) == 1 else None
        overview = await self._db.get_report_overview(date_from, date_to, queue_filter)
        s = overview["summary"]

        lines = [
            f"**{sched.name} — {period_label}**",
            f"Gesamt: **{s['total_calls']}** | Angenommen: **{s['answered']}** | Abgebrochen: **{s['abandoned']} ({s['abandon_rate_pct']}%)**",
            f"Ø Wartezeit: **{s['avg_wait_seconds']}s** | Max: **{s['max_wait_seconds']}s** | SLA: **{s['sla_pct']}%**",
        ]
        if overview["queues"]:
            lines.append("")
            for q in overview["queues"][:8]:
                lines.append(
                    f"- {q['queue_name']} ({q['queue_number']}): {q['answered']}/{q['total_calls']} angen., "
                    f"Abbruch {q['abandon_rate_pct']}%, SLA {q['sla_pct']}%"
                )

        payload = {
            "title": f"3CX Wallboard {period_label}: {sched.name}",
            "text": "\n".join(lines),
            "period": {"from": date_from, "to": date_to, "frequency": sched.frequency},
            "summary": s,
            "queues": overview["queues"],
        }
        resp = await self._http_client.post(sched.webhook_url, json=payload, timeout=10.0)
        resp.raise_for_status()
        await self._db.mark_schedule_sent(sched.id)
        return {"ok": True, "status_code": resp.status_code}
