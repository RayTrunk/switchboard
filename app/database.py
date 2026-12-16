"""Async SQLite persistence layer for boards and hourly KPI snapshots."""

from __future__ import annotations

import json
import secrets
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from app.models import (
    BoardCreate,
    BoardRecord,
    BoardUpdate,
    HourlyPoint,
    ReportScheduleCreate,
    ReportScheduleRecord,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def generate_read_only_token() -> str:
    """Generate a URL-safe 32-char read-only token for kiosk URLs."""
    return secrets.token_urlsafe(24)


class Database:
    """Manages SQLite schema, board configurations, and hourly snapshots."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self.db_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._init_schema()
        await self._seed_default_board_if_empty()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected.")
        return self._conn

    async def _init_schema(self) -> None:
        await self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS boards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                read_only_token TEXT NOT NULL,
                queue_numbers TEXT NOT NULL DEFAULT '[]',
                wait_warn_sec INTEGER NOT NULL DEFAULT 60,
                wait_crit_sec INTEGER NOT NULL DEFAULT 120,
                queue_len_warn INTEGER NOT NULL DEFAULT 3,
                queue_len_crit INTEGER NOT NULL DEFAULT 6,
                sla_target_sec INTEGER NOT NULL DEFAULT 30,
                webhook_url TEXT NOT NULL DEFAULT '',
                webhook_cooldown_sec INTEGER NOT NULL DEFAULT 300,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS hourly_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                board_slug TEXT NOT NULL,
                snapshot_date TEXT NOT NULL,
                hour INTEGER NOT NULL,
                answered INTEGER NOT NULL DEFAULT 0,
                abandoned INTEGER NOT NULL DEFAULT 0,
                avg_wait_seconds REAL NOT NULL DEFAULT 0,
                sla_pct REAL NOT NULL DEFAULT 100.0,
                waiting_peak INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                UNIQUE(board_slug, snapshot_date, hour)
            );

            CREATE INDEX IF NOT EXISTS idx_snapshots_board_date
                ON hourly_snapshots(board_slug, snapshot_date);

            CREATE TABLE IF NOT EXISTS queue_call_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                external_id TEXT DEFAULT NULL,
                event_date TEXT NOT NULL,
                event_time TEXT NOT NULL,
                weekday INTEGER NOT NULL,
                hour INTEGER NOT NULL,
                queue_number TEXT NOT NULL,
                queue_name TEXT NOT NULL DEFAULT '',
                outcome TEXT NOT NULL,
                wait_seconds INTEGER NOT NULL DEFAULT 0,
                talk_seconds INTEGER NOT NULL DEFAULT 0,
                sla_met INTEGER NOT NULL DEFAULT 0,
                agent_extension TEXT NOT NULL DEFAULT '',
                agent_name TEXT NOT NULL DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_call_events_date_queue
                ON queue_call_events(event_date, queue_number);

            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                admin_user TEXT NOT NULL,
                action TEXT NOT NULL,
                reason TEXT NOT NULL,
                date_from TEXT NOT NULL,
                date_to TEXT NOT NULL,
                queue_filter TEXT NOT NULL DEFAULT '',
                client_ip TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS report_schedules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                frequency TEXT NOT NULL DEFAULT 'daily',
                send_time TEXT NOT NULL DEFAULT '18:00',
                weekday INTEGER NOT NULL DEFAULT 4,
                queue_numbers TEXT NOT NULL DEFAULT '[]',
                webhook_url TEXT NOT NULL,
                last_sent_at TEXT DEFAULT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS group_states (
                group_number TEXT PRIMARY KEY,
                state_code TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS spam_check_cache (
                normalized_number TEXT PRIMARY KEY,
                provider TEXT NOT NULL,
                result_json TEXT NOT NULL,
                checked_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                is_secret INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS contacts_cache (
                id INTEGER PRIMARY KEY,
                first_name TEXT NOT NULL DEFAULT '',
                last_name TEXT NOT NULL DEFAULT '',
                company_name TEXT NOT NULL DEFAULT '',
                business TEXT NOT NULL DEFAULT '',
                business2 TEXT NOT NULL DEFAULT '',
                phone_number TEXT NOT NULL DEFAULT '',
                mobile2 TEXT NOT NULL DEFAULT '',
                home TEXT NOT NULL DEFAULT '',
                business_fax TEXT NOT NULL DEFAULT '',
                other TEXT NOT NULL DEFAULT '',
                email TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                department TEXT NOT NULL DEFAULT '',
                tag TEXT NOT NULL DEFAULT '',
                synced_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_contacts_lastname ON contacts_cache(last_name COLLATE NOCASE, first_name COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_contacts_company ON contacts_cache(company_name COLLATE NOCASE, last_name COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_contacts_business ON contacts_cache(business);
            CREATE INDEX IF NOT EXISTS idx_contacts_mobile ON contacts_cache(phone_number);
            """
        )
        await self.conn.commit()
        cur = await self.conn.execute("PRAGMA table_info(queue_call_events);")
        cols = {row["name"] for row in await cur.fetchall()}
        if "external_id" not in cols:
            await self.conn.execute(
                "ALTER TABLE queue_call_events ADD COLUMN external_id TEXT DEFAULT NULL;"
            )
        await self.conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_call_events_external_id
                ON queue_call_events(external_id) WHERE external_id IS NOT NULL;
            """
        )
        await self.conn.commit()

    async def _seed_default_board_if_empty(self) -> None:
        cursor = await self.conn.execute("SELECT COUNT(*) AS cnt FROM boards;")
        row = await cursor.fetchone()
        if row and row["cnt"] == 0:
            await self.create_board(
                BoardCreate(
                    slug="main",
                    name="Haupt-Wallboard",
                    queue_numbers=[],
                    wait_warn_sec=45,
                    wait_crit_sec=90,
                    queue_len_warn=3,
                    queue_len_crit=6,
                    sla_target_sec=30,
                    webhook_url="",
                    webhook_cooldown_sec=300,
                )
            )

    @staticmethod
    def _row_to_board(row: aiosqlite.Row) -> BoardRecord:
        queues_raw = row["queue_numbers"] or "[]"
        try:
            queues = json.loads(queues_raw)
        except json.JSONDecodeError:
            queues = []
        return BoardRecord(
            id=row["id"],
            slug=row["slug"],
            name=row["name"],
            read_only_token=row["read_only_token"],
            queue_numbers=[str(q) for q in queues],
            wait_warn_sec=row["wait_warn_sec"],
            wait_crit_sec=row["wait_crit_sec"],
            queue_len_warn=row["queue_len_warn"],
            queue_len_crit=row["queue_len_crit"],
            sla_target_sec=row["sla_target_sec"],
            webhook_url=row["webhook_url"] or "",
            webhook_cooldown_sec=row["webhook_cooldown_sec"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    async def list_boards(self) -> list[BoardRecord]:
        cursor = await self.conn.execute("SELECT * FROM boards ORDER BY id ASC;")
        rows = await cursor.fetchall()
        return [self._row_to_board(r) for r in rows]

    async def get_board_by_slug(self, slug: str) -> BoardRecord | None:
        cursor = await self.conn.execute("SELECT * FROM boards WHERE slug = ?;", (slug,))
        row = await cursor.fetchone()
        return self._row_to_board(row) if row else None

    async def create_board(self, payload: BoardCreate) -> BoardRecord:
        now = _utc_now_iso()
        token = payload.read_only_token or generate_read_only_token()
        await self.conn.execute(
            """
            INSERT INTO boards (
                slug, name, read_only_token, queue_numbers,
                wait_warn_sec, wait_crit_sec, queue_len_warn, queue_len_crit,
                sla_target_sec, webhook_url, webhook_cooldown_sec,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                payload.slug,
                payload.name,
                token,
                json.dumps(payload.queue_numbers),
                payload.wait_warn_sec,
                payload.wait_crit_sec,
                payload.queue_len_warn,
                payload.queue_len_crit,
                payload.sla_target_sec,
                payload.webhook_url,
                payload.webhook_cooldown_sec,
                now,
                now,
            ),
        )
        await self.conn.commit()
        board = await self.get_board_by_slug(payload.slug)
        assert board is not None
        return board

    async def update_board(self, slug: str, payload: BoardUpdate) -> BoardRecord | None:
        existing = await self.get_board_by_slug(slug)
        if existing is None:
            return None

        updates: dict[str, Any] = {}
        if payload.name is not None:
            updates["name"] = payload.name
        if payload.queue_numbers is not None:
            updates["queue_numbers"] = json.dumps(payload.queue_numbers)
        if payload.wait_warn_sec is not None:
            updates["wait_warn_sec"] = payload.wait_warn_sec
        if payload.wait_crit_sec is not None:
            updates["wait_crit_sec"] = payload.wait_crit_sec
        if payload.queue_len_warn is not None:
            updates["queue_len_warn"] = payload.queue_len_warn
        if payload.queue_len_crit is not None:
            updates["queue_len_crit"] = payload.queue_len_crit
        if payload.sla_target_sec is not None:
            updates["sla_target_sec"] = payload.sla_target_sec
        if payload.webhook_url is not None:
            updates["webhook_url"] = payload.webhook_url
        if payload.webhook_cooldown_sec is not None:
            updates["webhook_cooldown_sec"] = payload.webhook_cooldown_sec
        if payload.regenerate_token:
            updates["read_only_token"] = generate_read_only_token()

        updates["updated_at"] = _utc_now_iso()

        set_clause = ", ".join(f"{col} = ?" for col in updates.keys())
        values = list(updates.values()) + [slug]
        await self.conn.execute(f"UPDATE boards SET {set_clause} WHERE slug = ?;", values)
        await self.conn.commit()
        return await self.get_board_by_slug(slug)

    async def delete_board(self, slug: str) -> bool:
        cursor = await self.conn.execute("DELETE FROM boards WHERE slug = ?;", (slug,))
        await self.conn.execute("DELETE FROM hourly_snapshots WHERE board_slug = ?;", (slug,))
        await self.conn.commit()
        return cursor.rowcount > 0

    async def upsert_hourly_snapshot(
        self,
        board_slug: str,
        snapshot_date: str,
        hour: int,
        answered: int,
        abandoned: int,
        avg_wait_seconds: float,
        sla_pct: float,
        waiting_peak: int = 0,
    ) -> None:
        now = _utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO hourly_snapshots (
                board_slug, snapshot_date, hour, answered, abandoned,
                avg_wait_seconds, sla_pct, waiting_peak, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(board_slug, snapshot_date, hour) DO UPDATE SET
                answered = excluded.answered,
                abandoned = excluded.abandoned,
                avg_wait_seconds = excluded.avg_wait_seconds,
                sla_pct = excluded.sla_pct,
                waiting_peak = MAX(hourly_snapshots.waiting_peak, excluded.waiting_peak),
                updated_at = excluded.updated_at;
            """,
            (
                board_slug,
                snapshot_date,
                hour,
                answered,
                abandoned,
                round(avg_wait_seconds, 1),
                round(sla_pct, 1),
                waiting_peak,
                now,
            ),
        )
        await self.conn.commit()

    async def get_hourly_snapshots(
        self, board_slug: str, snapshot_date: str
    ) -> list[HourlyPoint]:
        cursor = await self.conn.execute(
            """
            SELECT hour, answered, abandoned, avg_wait_seconds, sla_pct
            FROM hourly_snapshots
            WHERE board_slug = ? AND snapshot_date = ?
            ORDER BY hour ASC;
            """,
            (board_slug, snapshot_date),
        )
        rows = await cursor.fetchall()
        return [
            HourlyPoint(
                hour=f"{row['hour']:02d}:00",
                answered=int(row["answered"]),
                abandoned=int(row["abandoned"]),
                avg_wait_seconds=int(round(row["avg_wait_seconds"])),
                sla_pct=round(float(row["sla_pct"]), 1),
            )
            for row in rows
        ]

    # ------------------------------------------------------------------
    # Long-Term Reporting (queue_call_events, audit_log, report_schedules)
    # ------------------------------------------------------------------

    async def insert_call_event(
        self,
        *,
        event_time: datetime,
        queue_number: str,
        queue_name: str,
        outcome: str,
        wait_seconds: int,
        talk_seconds: int = 0,
        sla_target_sec: int = 30,
        agent_extension: str = "",
        agent_name: str = "",
        external_id: str | None = None,
    ) -> None:
        utc_dt = event_time.astimezone(timezone.utc)
        event_date = utc_dt.strftime("%Y-%m-%d")
        iso_time = utc_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        sla_met = 1 if (outcome == "answered" and wait_seconds <= sla_target_sec) else 0
        await self.conn.execute(
            """
            INSERT OR IGNORE INTO queue_call_events (
                external_id, event_date, event_time, weekday, hour, queue_number, queue_name,
                outcome, wait_seconds, talk_seconds, sla_met, agent_extension, agent_name
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                external_id,
                event_date,
                iso_time,
                utc_dt.weekday(),
                utc_dt.hour,
                queue_number,
                queue_name,
                outcome,
                max(0, int(wait_seconds)),
                max(0, int(talk_seconds)),
                sla_met,
                agent_extension,
                agent_name,
            ),
        )
        await self.conn.commit()

    async def count_call_events(self) -> int:
        cursor = await self.conn.execute("SELECT COUNT(*) AS cnt FROM queue_call_events;")
        row = await cursor.fetchone()
        return int(row["cnt"]) if row else 0

    async def prune_old_call_events(self, retention_days: int = 365) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).strftime("%Y-%m-%d")
        cursor = await self.conn.execute(
            "DELETE FROM queue_call_events WHERE event_date < ?;", (cutoff,)
        )
        await self.conn.commit()
        return cursor.rowcount

    async def _aggregate_period_kpis(
        self, date_from: str, date_to: str, queue_number: str | None = None
    ) -> dict[str, Any]:
        where = "event_date >= ? AND event_date <= ?"
        params: list[Any] = [date_from, date_to]
        if queue_number:
            where += " AND queue_number = ?"
            params.append(queue_number)

        cursor = await self.conn.execute(
            f"""
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN outcome = 'answered' THEN 1 ELSE 0 END) AS answered,
                SUM(CASE WHEN outcome = 'abandoned' THEN 1 ELSE 0 END) AS abandoned,
                AVG(CASE WHEN outcome = 'answered' THEN wait_seconds END) AS avg_wait,
                MAX(wait_seconds) AS max_wait,
                SUM(sla_met) AS sla_met_cnt
            FROM queue_call_events
            WHERE {where};
            """,
            params,
        )
        row = await cursor.fetchone()
        total = int(row["total"] or 0) if row else 0
        answered = int(row["answered"] or 0) if row else 0
        abandoned = int(row["abandoned"] or 0) if row else 0
        avg_wait = int(round(float(row["avg_wait"] or 0))) if row else 0
        max_wait = int(row["max_wait"] or 0) if row else 0
        sla_met = int(row["sla_met_cnt"] or 0) if row else 0
        abandon_pct = round((abandoned / total) * 100.0, 1) if total > 0 else 0.0
        sla_pct = round((sla_met / total) * 100.0, 1) if total > 0 else 100.0
        return {
            "total_calls": total,
            "answered": answered,
            "abandoned": abandoned,
            "abandon_rate_pct": abandon_pct,
            "avg_wait_seconds": avg_wait,
            "max_wait_seconds": max_wait,
            "sla_pct": sla_pct,
        }

    async def get_report_overview(
        self, date_from: str, date_to: str, queue_number: str | None = None
    ) -> dict[str, Any]:
        """Return queue-only long-term KPIs, deltas vs previous period, daily series, and heatmap."""
        summary = await self._aggregate_period_kpis(date_from, date_to, queue_number)

        # Compute previous period of equal length for trend delta
        d_from = date.fromisoformat(date_from)
        d_to = date.fromisoformat(date_to)
        span_days = max(1, (d_to - d_from).days + 1)
        prev_to = (d_from - timedelta(days=1)).isoformat()
        prev_from = (d_from - timedelta(days=span_days)).isoformat()
        prev_summary = await self._aggregate_period_kpis(prev_from, prev_to, queue_number)

        where = "event_date >= ? AND event_date <= ?"
        params: list[Any] = [date_from, date_to]
        if queue_number:
            where += " AND queue_number = ?"
            params.append(queue_number)

        # Per-queue breakdown
        q_cur = await self.conn.execute(
            f"""
            SELECT
                queue_number,
                MAX(queue_name) AS queue_name,
                COUNT(*) AS total,
                SUM(CASE WHEN outcome = 'answered' THEN 1 ELSE 0 END) AS answered,
                SUM(CASE WHEN outcome = 'abandoned' THEN 1 ELSE 0 END) AS abandoned,
                AVG(CASE WHEN outcome = 'answered' THEN wait_seconds END) AS avg_wait,
                MAX(wait_seconds) AS max_wait,
                SUM(sla_met) AS sla_met_cnt
            FROM queue_call_events
            WHERE {where}
            GROUP BY queue_number
            ORDER BY total DESC, queue_number ASC;
            """,
            params,
        )
        queues = []
        for r in await q_cur.fetchall():
            tot = int(r["total"] or 0)
            ans = int(r["answered"] or 0)
            abd = int(r["abandoned"] or 0)
            sla_m = int(r["sla_met_cnt"] or 0)
            queues.append(
                {
                    "queue_number": r["queue_number"],
                    "queue_name": r["queue_name"] or f"Queue {r['queue_number']}",
                    "total_calls": tot,
                    "answered": ans,
                    "abandoned": abd,
                    "abandon_rate_pct": round((abd / tot) * 100.0, 1) if tot > 0 else 0.0,
                    "avg_wait_seconds": int(round(float(r["avg_wait"] or 0))),
                    "max_wait_seconds": int(r["max_wait"] or 0),
                    "sla_pct": round((sla_m / tot) * 100.0, 1) if tot > 0 else 100.0,
                }
            )

        # Daily trend
        d_cur = await self.conn.execute(
            f"""
            SELECT
                event_date,
                COUNT(*) AS total,
                SUM(CASE WHEN outcome = 'answered' THEN 1 ELSE 0 END) AS answered,
                SUM(CASE WHEN outcome = 'abandoned' THEN 1 ELSE 0 END) AS abandoned,
                AVG(CASE WHEN outcome = 'answered' THEN wait_seconds END) AS avg_wait,
                SUM(sla_met) AS sla_met_cnt
            FROM queue_call_events
            WHERE {where}
            GROUP BY event_date
            ORDER BY event_date ASC;
            """,
            params,
        )
        daily = []
        for r in await d_cur.fetchall():
            tot = int(r["total"] or 0)
            sla_m = int(r["sla_met_cnt"] or 0)
            daily.append(
                {
                    "date": r["event_date"],
                    "total_calls": tot,
                    "answered": int(r["answered"] or 0),
                    "abandoned": int(r["abandoned"] or 0),
                    "avg_wait_seconds": int(round(float(r["avg_wait"] or 0))),
                    "sla_pct": round((sla_m / tot) * 100.0, 1) if tot > 0 else 100.0,
                }
            )

        # Peak Heatmap (weekday 0..6 x hour 0..23)
        h_cur = await self.conn.execute(
            f"""
            SELECT weekday, hour, COUNT(*) AS calls, AVG(wait_seconds) AS avg_wait
            FROM queue_call_events
            WHERE {where}
            GROUP BY weekday, hour;
            """,
            params,
        )
        heatmap = [
            {
                "weekday": int(r["weekday"]),
                "hour": int(r["hour"]),
                "calls": int(r["calls"] or 0),
                "avg_wait_seconds": int(round(float(r["avg_wait"] or 0))),
            }
            for r in await h_cur.fetchall()
        ]

        return {
            "date_from": date_from,
            "date_to": date_to,
            "queue_filter": queue_number or "",
            "summary": summary,
            "previous_summary": prev_summary,
            "queues": queues,
            "daily": daily,
            "heatmap": heatmap,
        }

    async def get_agent_report(
        self, date_from: str, date_to: str, queue_number: str | None = None
    ) -> list[dict[str, Any]]:
        """Per-agent metrics — MUST ONLY be called after recording an audit_log entry."""
        where = "event_date >= ? AND event_date <= ? AND outcome = 'answered' AND agent_extension != ''"
        params: list[Any] = [date_from, date_to]
        if queue_number:
            where += " AND queue_number = ?"
            params.append(queue_number)

        cursor = await self.conn.execute(
            f"""
            SELECT
                agent_extension,
                MAX(agent_name) AS agent_name,
                COUNT(*) AS answered,
                AVG(wait_seconds) AS avg_wait,
                AVG(talk_seconds) AS avg_talk,
                SUM(sla_met) AS sla_met_cnt
            FROM queue_call_events
            WHERE {where}
            GROUP BY agent_extension
            ORDER BY answered DESC, agent_extension ASC;
            """,
            params,
        )
        results = []
        for r in await cursor.fetchall():
            ans = int(r["answered"] or 0)
            sla_m = int(r["sla_met_cnt"] or 0)
            results.append(
                {
                    "extension": r["agent_extension"],
                    "name": r["agent_name"] or f"Agent {r['agent_extension']}",
                    "answered": ans,
                    "avg_wait_seconds": int(round(float(r["avg_wait"] or 0))),
                    "avg_talk_seconds": int(round(float(r["avg_talk"] or 0))),
                    "sla_pct": round((sla_m / ans) * 100.0, 1) if ans > 0 else 100.0,
                }
            )
        return results

    async def add_audit_log(
        self,
        *,
        admin_user: str,
        action: str,
        reason: str,
        date_from: str,
        date_to: str,
        queue_filter: str = "",
        client_ip: str = "",
    ) -> int:
        now = _utc_now_iso()
        cursor = await self.conn.execute(
            """
            INSERT INTO audit_log (
                created_at, admin_user, action, reason, date_from, date_to, queue_filter, client_ip
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (now, admin_user, action, reason, date_from, date_to, queue_filter, client_ip),
        )
        await self.conn.commit()
        return int(cursor.lastrowid or 0)

    async def list_audit_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        cursor = await self.conn.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?;", (limit,)
        )
        rows = await cursor.fetchall()
        return [
            {
                "id": r["id"],
                "created_at": r["created_at"],
                "admin_user": r["admin_user"],
                "action": r["action"],
                "reason": r["reason"],
                "date_from": r["date_from"],
                "date_to": r["date_to"],
                "queue_filter": r["queue_filter"],
                "client_ip": r["client_ip"],
            }
            for r in rows
        ]

    @staticmethod
    def _row_to_schedule(row: aiosqlite.Row) -> ReportScheduleRecord:
        try:
            q_nums = json.loads(row["queue_numbers"] or "[]")
        except json.JSONDecodeError:
            q_nums = []
        return ReportScheduleRecord(
            id=row["id"],
            name=row["name"],
            enabled=bool(row["enabled"]),
            frequency=row["frequency"],
            send_time=row["send_time"],
            weekday=int(row["weekday"]),
            queue_numbers=[str(q) for q in q_nums],
            webhook_url=row["webhook_url"],
            last_sent_at=row["last_sent_at"],
            created_at=row["created_at"],
        )

    async def list_report_schedules(self) -> list[ReportScheduleRecord]:
        cursor = await self.conn.execute("SELECT * FROM report_schedules ORDER BY id ASC;")
        return [self._row_to_schedule(r) for r in await cursor.fetchall()]

    async def get_report_schedule(self, schedule_id: int) -> ReportScheduleRecord | None:
        cursor = await self.conn.execute(
            "SELECT * FROM report_schedules WHERE id = ?;", (schedule_id,)
        )
        row = await cursor.fetchone()
        return self._row_to_schedule(row) if row else None

    async def create_report_schedule(
        self, payload: ReportScheduleCreate
    ) -> ReportScheduleRecord:
        now = _utc_now_iso()
        cursor = await self.conn.execute(
            """
            INSERT INTO report_schedules (
                name, enabled, frequency, send_time, weekday, queue_numbers, webhook_url, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                payload.name,
                1 if payload.enabled else 0,
                payload.frequency,
                payload.send_time,
                payload.weekday,
                json.dumps(payload.queue_numbers),
                payload.webhook_url,
                now,
            ),
        )
        await self.conn.commit()
        rec = await self.get_report_schedule(int(cursor.lastrowid or 0))
        assert rec is not None
        return rec

    async def delete_report_schedule(self, schedule_id: int) -> bool:
        cursor = await self.conn.execute(
            "DELETE FROM report_schedules WHERE id = ?;", (schedule_id,)
        )
        await self.conn.commit()
        return cursor.rowcount > 0

    async def mark_schedule_sent(self, schedule_id: int) -> None:
        await self.conn.execute(
            "UPDATE report_schedules SET last_sent_at = ? WHERE id = ?;",
            (_utc_now_iso(), schedule_id),
        )
        await self.conn.commit()

    async def get_group_states(self) -> dict[str, str]:
        cursor = await self.conn.execute("SELECT group_number, state_code FROM group_states;")
        return {str(r["group_number"]): str(r["state_code"]) for r in await cursor.fetchall()}

    async def set_group_state(self, group_number: str, state_code: str) -> None:
        cleaned = state_code.strip().upper()
        if not cleaned:
            await self.conn.execute("DELETE FROM group_states WHERE group_number = ?;", (group_number,))
        else:
            await self.conn.execute(
                """
                INSERT INTO group_states (group_number, state_code, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(group_number) DO UPDATE SET
                    state_code = excluded.state_code,
                    updated_at = excluded.updated_at;
                """,
                (group_number, cleaned, _utc_now_iso()),
            )
        await self.conn.commit()

    async def get_cached_spam_check(
        self, normalized_number: str, max_age_days: int = 7
    ) -> dict[str, Any] | None:
        cursor = await self.conn.execute(
            "SELECT provider, result_json, checked_at FROM spam_check_cache WHERE normalized_number = ?;",
            (normalized_number,),
        )
        row = await cursor.fetchone()
        if not row:
            return None
        try:
            checked_dt = datetime.fromisoformat(str(row["checked_at"]).replace("Z", "+00:00"))
            if datetime.now(timezone.utc) - checked_dt > timedelta(days=max_age_days):
                return None
            result = json.loads(row["result_json"])
            result["cached"] = True
            result["checked_at"] = row["checked_at"]
            return result
        except Exception:
            return None

    async def save_spam_check(
        self, normalized_number: str, provider: str, result: dict[str, Any]
    ) -> None:
        now = _utc_now_iso()
        await self.conn.execute(
            """
            INSERT INTO spam_check_cache (normalized_number, provider, result_json, checked_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(normalized_number) DO UPDATE SET
                provider = excluded.provider,
                result_json = excluded.result_json,
                checked_at = excluded.checked_at;
            """,
            (normalized_number, provider, json.dumps(result, ensure_ascii=False), now),
        )
        await self.conn.commit()

    async def get_all_app_settings(self) -> dict[str, tuple[str, bool]]:
        cursor = await self.conn.execute("SELECT key, value, is_secret FROM app_settings;")
        return {
            str(r["key"]): (str(r["value"]), bool(r["is_secret"]))
            for r in await cursor.fetchall()
        }

    async def set_app_settings(self, items: list[tuple[str, str, bool]]) -> None:
        now = _utc_now_iso()
        for key, value, is_secret in items:
            await self.conn.execute(
                """
                INSERT INTO app_settings (key, value, is_secret, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    is_secret = excluded.is_secret,
                    updated_at = excluded.updated_at;
                """,
                (key, value, 1 if is_secret else 0, now),
            )
        await self.conn.commit()

    # ------------------------------------------------------------------
    # Local 3CX Phonebook Cache (contacts_cache)
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_contact(r: aiosqlite.Row) -> dict[str, Any]:
        return {
            "id": int(r["id"]),
            "first_name": str(r["first_name"] or ""),
            "last_name": str(r["last_name"] or ""),
            "company_name": str(r["company_name"] or ""),
            "business": str(r["business"] or ""),
            "business2": str(r["business2"] or ""),
            "phone_number": str(r["phone_number"] or ""),
            "mobile2": str(r["mobile2"] or ""),
            "home": str(r["home"] or ""),
            "business_fax": str(r["business_fax"] or ""),
            "other": str(r["other"] or ""),
            "email": str(r["email"] or ""),
            "title": str(r["title"] or ""),
            "department": str(r["department"] or ""),
            "tag": str(r["tag"] or ""),
        }

    async def replace_contacts_cache(self, contacts: list[dict[str, Any]]) -> int:
        """Atomically replace all cached 3CX contacts."""
        now = _utc_now_iso()
        await self.conn.execute("DELETE FROM contacts_cache;")
        rows = [
            (
                int(c.get("id") or c.get("Id") or 0),
                str(c.get("first_name", c.get("FirstName")) or ""),
                str(c.get("last_name", c.get("LastName")) or ""),
                str(c.get("company_name", c.get("CompanyName")) or ""),
                str(c.get("business", c.get("Business")) or ""),
                str(c.get("business2", c.get("Business2")) or ""),
                str(c.get("phone_number", c.get("PhoneNumber")) or ""),
                str(c.get("mobile2", c.get("Mobile2")) or ""),
                str(c.get("home", c.get("Home")) or ""),
                str(c.get("business_fax", c.get("BusinessFax")) or ""),
                str(c.get("other", c.get("Other")) or ""),
                str(c.get("email", c.get("Email")) or ""),
                str(c.get("title", c.get("Title")) or ""),
                str(c.get("department", c.get("Department")) or ""),
                str(c.get("tag", c.get("Tag")) or ""),
                now,
            )
            for c in contacts
            if (c.get("id") or c.get("Id")) is not None
        ]
        if rows:
            await self.conn.executemany(
                """
                INSERT OR REPLACE INTO contacts_cache (
                    id, first_name, last_name, company_name, business, business2,
                    phone_number, mobile2, home, business_fax, other, email,
                    title, department, tag, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                rows,
            )
        await self.set_app_settings([("contacts_last_synced_at", now, False)])
        return len(rows)

    async def upsert_contact_cache(self, c: dict[str, Any]) -> None:
        cid = c.get("id") or c.get("Id")
        if cid is None:
            return
        now = _utc_now_iso()
        await self.conn.execute(
            """
            INSERT OR REPLACE INTO contacts_cache (
                id, first_name, last_name, company_name, business, business2,
                phone_number, mobile2, home, business_fax, other, email,
                title, department, tag, synced_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                int(cid),
                str(c.get("first_name", c.get("FirstName")) or ""),
                str(c.get("last_name", c.get("LastName")) or ""),
                str(c.get("company_name", c.get("CompanyName")) or ""),
                str(c.get("business", c.get("Business")) or ""),
                str(c.get("business2", c.get("Business2")) or ""),
                str(c.get("phone_number", c.get("PhoneNumber")) or ""),
                str(c.get("mobile2", c.get("Mobile2")) or ""),
                str(c.get("home", c.get("Home")) or ""),
                str(c.get("business_fax", c.get("BusinessFax")) or ""),
                str(c.get("other", c.get("Other")) or ""),
                str(c.get("email", c.get("Email")) or ""),
                str(c.get("title", c.get("Title")) or ""),
                str(c.get("department", c.get("Department")) or ""),
                str(c.get("tag", c.get("Tag")) or ""),
                now,
            ),
        )
        await self.conn.commit()

    async def delete_contact_cache(self, contact_id: int) -> None:
        await self.conn.execute("DELETE FROM contacts_cache WHERE id = ?;", (contact_id,))
        await self.conn.commit()

    async def get_contacts_cache_meta(self) -> dict[str, Any]:
        cur = await self.conn.execute("SELECT COUNT(*) AS cnt, MAX(synced_at) AS last_ts FROM contacts_cache;")
        row = await cur.fetchone()
        cnt = int(row["cnt"] or 0) if row else 0
        stored = await self.get_all_app_settings()
        last_synced = stored.get("contacts_last_synced_at", ("", False))[0] or (str(row["last_ts"] or "") if row else "")
        return {"count": cnt, "last_synced_at": last_synced or None}

    async def contact_exists_in_cache(self, business: str, mobile: str) -> bool:
        clauses: list[str] = []
        params: list[Any] = []
        if business:
            clauses.append("business = ?")
            params.append(business)
        if mobile:
            clauses.append("phone_number = ?")
            params.append(mobile)
        if not clauses:
            return False
        cur = await self.conn.execute(
            f"SELECT 1 FROM contacts_cache WHERE {' OR '.join(clauses)} LIMIT 1;",
            params,
        )
        return (await cur.fetchone()) is not None

    async def query_contacts_cache(
        self,
        *,
        q: str = "",
        letter: str = "",
        sort: str = "lastname",
        skip: int = 0,
        top: int = 50,
    ) -> tuple[int, list[dict[str, Any]]]:
        where_parts: list[str] = []
        params: list[Any] = []
        needle = q.strip()
        if needle:
            like = f"%{needle}%"
            where_parts.append(
                "(first_name LIKE ? COLLATE NOCASE OR last_name LIKE ? COLLATE NOCASE "
                "OR company_name LIKE ? COLLATE NOCASE OR business LIKE ? COLLATE NOCASE "
                "OR phone_number LIKE ? COLLATE NOCASE OR email LIKE ? COLLATE NOCASE "
                "OR tag LIKE ? COLLATE NOCASE)"
            )
            params.extend([like] * 7)
        ltr = letter.strip().upper()
        if len(ltr) == 1 and ltr.isalpha():
            pref = f"{ltr}%"
            where_parts.append(
                "(last_name LIKE ? COLLATE NOCASE OR company_name LIKE ? COLLATE NOCASE OR first_name LIKE ? COLLATE NOCASE)"
            )
            params.extend([pref, pref, pref])

        where_sql = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""
        order_map = {
            "lastname": "last_name COLLATE NOCASE ASC, first_name COLLATE NOCASE ASC",
            "company": "company_name COLLATE NOCASE ASC, last_name COLLATE NOCASE ASC",
            "newest": "id DESC",
        }
        order_sql = order_map.get(sort, order_map["lastname"])

        cnt_cur = await self.conn.execute(f"SELECT COUNT(*) AS cnt FROM contacts_cache {where_sql};", params)
        cnt_row = await cnt_cur.fetchone()
        total = int(cnt_row["cnt"] or 0) if cnt_row else 0

        cur = await self.conn.execute(
            f"SELECT * FROM contacts_cache {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?;",
            [*params, top, skip],
        )
        rows = [self._row_to_contact(r) for r in await cur.fetchall()]
        return total, rows
