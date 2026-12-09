"""FastAPI application entry point for the 3CX V20 Wallboard."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiosqlite
import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles

from app.auth import TokenManager
from app.broadcaster import SSEBroadcaster
from app.collector import DataCollector, RawPbxData
from app.config import Settings, get_settings
from app.crypto import SecretVault, hash_password, verify_password
from app.database import Database
from app.engine import StateEngine
from app.models import (
    AgentQueueToggleRequest,
    AgentReportRequest,
    AppSettingsUpdate,
    BlacklistNumberCreate,
    BoardCreate,
    BoardRecord,
    BoardUpdate,
    GroupHoursOverrideRequest,
    GroupStateUpdate,
    HolidayApplyRequest,
    ReportScheduleCreate,
    ReportScheduleRecord,
    SpamCheckRequest,
    Test3cxConnectionRequest,
)
from app.spam import check_spam_reputation, normalize_phone
from app.holidays import (
    BUNDESLAENDER,
    COUNTRY_NAMES,
    annotate_with_existing,
    fetch_public_holidays,
    push_holidays_to_3cx,
)
from app.reports import (
    ReportScheduler,
    build_queue_report_csv,
    seed_mock_call_events_if_empty,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
security = HTTPBasic()


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    """Application factory (enables clean testing with isolated settings/DB)."""
    settings = custom_settings or get_settings()
    configure_logging(settings.log_level)
    logger = logging.getLogger("app.main")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(settings.database_path)
        await db.connect()

        key_file = Path(settings.database_path).parent / ".master.key"
        vault = SecretVault(settings.app_secret_key, key_file)

        # Overlay persisted (and encrypted) settings from SQLite onto live settings
        app.state.admin_pass_hash = ""
        stored = await db.get_all_app_settings()
        for k, (raw_val, is_secret) in stored.items():
            val = vault.decrypt(raw_val) if is_secret else raw_val
            if k == "admin_pass_hash":
                app.state.admin_pass_hash = raw_val
            elif k in {"mock_mode", "verify_ssl"}:
                setattr(settings, k, val.lower() == "true")
            elif k in {"system_alert_cooldown_sec", "backup_max_age_hours", "spam_cache_days"}:
                try:
                    setattr(settings, k, int(val))
                except ValueError:
                    pass
            elif hasattr(settings, k):
                setattr(settings, k, val.rstrip("/") if k == "threecx_url" else val)

        http_client = httpx.AsyncClient(verify=settings.verify_ssl)

        token_manager = TokenManager(settings, http_client)
        engine = StateEngine(db, http_client)
        broadcaster = SSEBroadcaster(heartbeat_interval_sec=settings.heartbeat_interval_sec)

        async def handle_collector_update(raw: RawPbxData) -> None:
            boards = await db.list_boards()
            for board in boards:
                state = await engine.build_board_state(board, raw)
                await broadcaster.publish(state)

        async def handle_call_event(ev: dict[str, Any]) -> None:
            await db.insert_call_event(
                event_time=ev["event_time"],
                queue_number=ev["queue_number"],
                queue_name=ev["queue_name"],
                outcome=ev["outcome"],
                wait_seconds=ev["wait_seconds"],
                talk_seconds=ev.get("talk_seconds", 0),
                agent_extension=ev.get("agent_extension", ""),
                agent_name=ev.get("agent_name", ""),
                external_id=ev.get("external_id"),
            )

        collector = DataCollector(
            settings=settings,
            token_manager=token_manager,
            on_update=handle_collector_update,
            on_call_event=handle_call_event,
        )
        report_scheduler = ReportScheduler(db, http_client)

        if settings.mock_mode:
            await seed_mock_call_events_if_empty(db)
        await db.prune_old_call_events(retention_days=365)

        app.state.settings = settings
        app.state.vault = vault
        app.state.http_client = http_client
        app.state.db = db
        app.state.token_manager = token_manager
        app.state.engine = engine
        app.state.broadcaster = broadcaster
        app.state.collector = collector
        app.state.report_scheduler = report_scheduler

        await collector.start()
        await report_scheduler.start()

        boards = await db.list_boards()
        if boards:
            first = boards[0]
            logger.info(
                "Wallboard ready -> Kiosk: http://localhost:%s/board/%s?key=%s | Admin: http://localhost:%s/admin",
                settings.port,
                first.slug,
                first.read_only_token,
                settings.port,
            )

        try:
            yield
        finally:
            await report_scheduler.stop()
            await collector.stop()
            await db.close()
            await http_client.aclose()
            logger.info("3CX Wallboard shutdown complete.")

    app = FastAPI(
        title="SwitchBoard",
        version="1.2.0",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    def require_admin(
        request: Request,
        credentials: HTTPBasicCredentials = Depends(security),
    ) -> str:
        user_ok = secrets.compare_digest(
            credentials.username.encode("utf-8"),
            settings.admin_user.encode("utf-8"),
        )
        stored_hash: str = getattr(request.app.state, "admin_pass_hash", "")
        if stored_hash:
            pass_ok = verify_password(credentials.password, stored_hash)
        else:
            pass_ok = secrets.compare_digest(
                credentials.password.encode("utf-8"),
                settings.admin_pass.encode("utf-8"),
            )
        if not (user_ok and pass_ok):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Ungültige Admin-Zugangsdaten",
                headers={"WWW-Authenticate": 'Basic realm="3CX Wallboard Admin"'},
            )
        return credentials.username

    async def verify_board_access(
        request: Request, board_slug: str, key: str
    ) -> BoardRecord:
        db: Database = request.app.state.db
        board = await db.get_board_by_slug(board_slug)
        if board is None or not secrets.compare_digest(board.read_only_token, key):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ungültiges Board oder fehlender/falscher Zugriffsschlüssel.",
            )
        return board

    # ------------------------------------------------------------------
    # Public / Kiosk Routes
    # ------------------------------------------------------------------

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse(url="/admin", status_code=status.HTTP_302_FOUND)

    @app.get("/health")
    async def health(request: Request) -> dict[str, Any]:
        collector: DataCollector = request.app.state.collector
        broadcaster: SSEBroadcaster = request.app.state.broadcaster
        return {
            "status": "ok",
            "pbx_connected": collector.data.pbx_connected,
            "mock_mode": settings.mock_mode,
            "sse_clients": broadcaster.subscriber_count(),
        }

    @app.get("/board/{board_slug}", response_model=None)
    async def serve_wallboard(
        request: Request,
        board_slug: str,
        key: str = Query(default=""),
    ):
        db: Database = request.app.state.db
        board = await db.get_board_by_slug(board_slug)
        if board is None or not key or not secrets.compare_digest(board.read_only_token, key):
            return HTMLResponse(
                content=(
                    "<!doctype html><html lang='de'><head><meta charset='utf-8'>"
                    "<title>Zugriff verweigert</title>"
                    "<style>body{margin:0;height:100vh;display:grid;place-items:center;"
                    "background:#0b0f17;color:#f1f5f9;font-family:system-ui,sans-serif;}"
                    ".box{padding:2rem 2.5rem;border:1px solid #ef4444;border-radius:12px;"
                    "background:#111827;text-align:center;max-width:460px;}"
                    "h1{margin:0 0 .75rem;color:#f87171;font-size:1.5rem;}"
                    "p{margin:0;color:#94a3b8;line-height:1.5;}</style></head>"
                    "<body><div class='box'><h1>Zugriff verweigert (403)</h1>"
                    "<p>Ungültiger Board-Slug oder fehlender Read-Only-Key. "
                    "Bitte kopiere die vollständige Kiosk-URL aus dem Admin-Bereich.</p>"
                    "</div></body></html>"
                ),
                status_code=status.HTTP_403_FORBIDDEN,
            )
        return FileResponse(STATIC_DIR / "wallboard.html")

    @app.get("/api/stream/{board_slug}")
    async def stream_board(
        request: Request,
        board_slug: str,
        key: str = Query(..., min_length=1),
    ) -> StreamingResponse:
        board = await verify_board_access(request, board_slug, key)
        engine: StateEngine = request.app.state.engine
        collector: DataCollector = request.app.state.collector
        broadcaster: SSEBroadcaster = request.app.state.broadcaster

        initial_state = await engine.build_board_state(board, collector.data)

        return StreamingResponse(
            broadcaster.subscribe(board.slug, initial_state=initial_state),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # ------------------------------------------------------------------
    # Admin UI & REST API (HTTP Basic Auth)
    # ------------------------------------------------------------------

    @app.get("/admin", include_in_schema=False)
    async def serve_admin(_user: str = Depends(require_admin)) -> FileResponse:
        return FileResponse(STATIC_DIR / "admin.html")

    @app.get("/api/admin/status")
    async def admin_status(
        request: Request, _user: str = Depends(require_admin)
    ) -> dict[str, Any]:
        collector: DataCollector = request.app.state.collector
        broadcaster: SSEBroadcaster = request.app.state.broadcaster
        return {
            "pbx_connected": collector.data.pbx_connected,
            "mock_mode": settings.mock_mode,
            "sse_clients": broadcaster.subscriber_count(),
            "fast_poll_latency_ms": collector.data.fast_poll_latency_ms,
            "last_fast_poll": (
                collector.data.last_fast_poll.isoformat().replace("+00:00", "Z")
                if collector.data.last_fast_poll
                else None
            ),
            "last_slow_poll": (
                collector.data.last_slow_poll.isoformat().replace("+00:00", "Z")
                if collector.data.last_slow_poll
                else None
            ),
        }

    @app.get("/api/admin/pbx-status")
    async def admin_pbx_status(
        request: Request, _user: str = Depends(require_admin)
    ) -> dict[str, Any]:
        collector: DataCollector = request.app.state.collector
        broadcaster: SSEBroadcaster = request.app.state.broadcaster
        raw = collector.data
        sys_st = raw.system_status or {}

        free_bytes = float(sys_st.get("FreeDiskSpace") or 0)
        total_bytes = float(sys_st.get("TotalDiskSpace") or 0)
        system_summary = {
            "version": str(sys_st.get("Version") or "—"),
            "license_active": bool(sys_st.get("LicenseActive", False)),
            "support": bool(sys_st.get("Support", False)),
            "maintenance_expires_at": str(sys_st.get("MaintenanceExpiresAt") or ""),
            "calls_active": int(sys_st.get("CallsActive") or len(raw.active_calls)),
            "max_sim_calls": int(sys_st.get("MaxSimCalls") or 0),
            "extensions_registered": int(sys_st.get("ExtensionsRegistered") or 0),
            "extensions_total": int(sys_st.get("ExtensionsTotal") or len(raw.users)),
            "max_user_extensions": int(sys_st.get("MaxUserExtensions") or 0),
            "trunks_registered": int(sys_st.get("TrunksRegistered") or 0),
            "trunks_total": int(sys_st.get("TrunksTotal") or len(raw.trunks)),
            "disk_usage_pct": int(sys_st.get("DiskUsage") or 0),
            "free_disk_gb": round(free_bytes / (1024**3), 1) if free_bytes else 0.0,
            "total_disk_gb": round(total_bytes / (1024**3), 1) if total_bytes else 0.0,
            "has_not_running_services": bool(sys_st.get("HasNotRunningServices", False)),
        }

        trunks = [
            {
                "number": str(t.get("Number") or ""),
                "name": str(t.get("AuthID") or t.get("ExternalNumber") or t.get("Number") or ""),
                "is_online": bool(t.get("IsOnline", False)),
                "direction": str(t.get("Direction") or "Both"),
                "simultaneous_calls": int(t.get("SimultaneousCalls") or 0),
                "outbound_caller_id": str(t.get("OutboundCallerID") or ""),
                "tags": t.get("Tags") if isinstance(t.get("Tags"), list) else [],
            }
            for t in raw.trunks
        ]

        services = [
            {
                "name": str(s.get("Name") or ""),
                "display_name": str(s.get("DisplayName") or s.get("Name") or ""),
                "status": str(s.get("Status") or "Unknown"),
                "memory_mb": round(float(s.get("MemoryUsed") or 0) / (1024**2), 1),
            }
            for s in raw.services
        ]

        def _format_event_msg(ev: dict[str, Any]) -> str:
            msg = str(ev.get("Message") or "")
            params = ev.get("Params") or []
            if isinstance(params, list):
                for idx, val in enumerate(params, start=1):
                    msg = msg.replace(f"%{idx}$s", str(val))
            return " ".join(msg.split())

        events = [
            {
                "id": ev.get("Id"),
                "type": str(ev.get("Type") or "Info"),
                "source": str(ev.get("Source") or ""),
                "message": _format_event_msg(ev),
                "time": str(ev.get("TimeGenerated") or ""),
            }
            for ev in raw.event_logs[:15]
        ]

        active_calls = [
            {
                "id": str(c.get("Id") or ""),
                "status": str(c.get("Status") or ""),
                "caller": str(c.get("Caller") or ""),
                "callee": str(c.get("Callee") or c.get("QueueNumber") or ""),
                "established_at": str(c.get("EstablishedAt") or ""),
            }
            for c in raw.active_calls[:30]
        ]

        # Strictly omit DownloadLink tokens from backups
        backups = sorted(
            [
                {
                    "filename": str(b.get("FileName") or ""),
                    "created_at": str(b.get("CreationTime") or ""),
                    "size_mb": round(float(b.get("Size") or 0) / (1024**2), 1),
                }
                for b in raw.backups
            ],
            key=lambda x: x["created_at"],
            reverse=True,
        )

        return {
            "pbx_connected": raw.pbx_connected,
            "mock_mode": settings.mock_mode,
            "fast_poll_latency_ms": raw.fast_poll_latency_ms,
            "sse_clients": broadcaster.subscriber_count(),
            "last_fast_poll": (
                raw.last_fast_poll.isoformat().replace("+00:00", "Z")
                if raw.last_fast_poll
                else None
            ),
            "last_slow_poll": (
                raw.last_slow_poll.isoformat().replace("+00:00", "Z")
                if raw.last_slow_poll
                else None
            ),
            "system": system_summary,
            "trunks": sorted(trunks, key=lambda item: (item["is_online"], item["number"])),
            "services": sorted(services, key=lambda item: (item["status"] == "Running", item["name"].lower())),
            "active_calls": active_calls,
            "events": events,
            "backups": backups,
            "backup_max_age_hours": settings.backup_max_age_hours,
            "system_alert_webhook_configured": bool(settings.system_alert_webhook_url.strip()),
        }

    @app.post("/api/admin/boards/{slug}/test-webhook")
    async def test_board_webhook(
        request: Request,
        slug: str,
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        http_client: httpx.AsyncClient = request.app.state.http_client
        board = await db.get_board_by_slug(slug)
        if board is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board nicht gefunden.")
        if not board.webhook_url:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Für dieses Board ist keine Webhook-URL hinterlegt.")
        payload = {
            "title": f"3CX Wallboard Test-Alert: {board.name}",
            "text": f"Test-Benachrichtigung für Board '{board.name}' (/{board.slug}).",
            "board_slug": board.slug,
            "test": True,
        }
        try:
            resp = await http_client.post(board.webhook_url, json=payload, timeout=5.0)
            return {"ok": resp.is_success, "status_code": resp.status_code}
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Webhook-Test fehlgeschlagen: {exc}",
            )

    @app.get("/api/admin/queues")
    async def admin_queues(
        request: Request, _user: str = Depends(require_admin)
    ) -> list[dict[str, str]]:
        collector: DataCollector = request.app.state.collector
        result = []
        for q in collector.data.queues:
            num = str(q.get("Number", "")).strip()
            if num:
                result.append(
                    {
                        "number": num,
                        "name": str(q.get("Name") or f"Queue {num}").strip(),
                    }
                )
        return sorted(result, key=lambda item: item["number"])

    @app.get("/api/admin/boards", response_model=list[BoardRecord])
    async def list_boards(
        request: Request, _user: str = Depends(require_admin)
    ) -> list[BoardRecord]:
        db: Database = request.app.state.db
        return await db.list_boards()

    @app.post(
        "/api/admin/boards",
        response_model=BoardRecord,
        status_code=status.HTTP_201_CREATED,
    )
    async def create_board(
        request: Request,
        payload: BoardCreate,
        _user: str = Depends(require_admin),
    ) -> BoardRecord:
        db: Database = request.app.state.db
        engine: StateEngine = request.app.state.engine
        collector: DataCollector = request.app.state.collector
        broadcaster: SSEBroadcaster = request.app.state.broadcaster

        try:
            board = await db.create_board(payload)
        except aiosqlite.IntegrityError:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Ein Board mit dem Slug '{payload.slug}' existiert bereits.",
            )

        state = await engine.build_board_state(board, collector.data)
        await broadcaster.publish(state, force=True)
        return board

    @app.put("/api/admin/boards/{slug}", response_model=BoardRecord)
    async def update_board(
        request: Request,
        slug: str,
        payload: BoardUpdate,
        _user: str = Depends(require_admin),
    ) -> BoardRecord:
        db: Database = request.app.state.db
        engine: StateEngine = request.app.state.engine
        collector: DataCollector = request.app.state.collector
        broadcaster: SSEBroadcaster = request.app.state.broadcaster

        board = await db.update_board(slug, payload)
        if board is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Board '{slug}' nicht gefunden.",
            )

        broadcaster.invalidate_board(slug)
        state = await engine.build_board_state(board, collector.data)
        await broadcaster.publish(state, force=True)
        return board

    @app.delete("/api/admin/boards/{slug}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_board(
        request: Request,
        slug: str,
        _user: str = Depends(require_admin),
    ) -> None:
        db: Database = request.app.state.db
        broadcaster: SSEBroadcaster = request.app.state.broadcaster
        deleted = await db.delete_board(slug)
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Board '{slug}' nicht gefunden.",
            )
        broadcaster.invalidate_board(slug)

    # ------------------------------------------------------------------
    # Long-Term Reporting, Audited Agent Access & Webhook Schedules
    # ------------------------------------------------------------------

    def _default_date_range(date_from: str | None, date_to: str | None) -> tuple[str, str]:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        d_to = date_to or today
        d_from = date_from or (datetime.now(timezone.utc) - timedelta(days=6)).strftime("%Y-%m-%d")
        return d_from, d_to

    @app.get("/api/admin/reports/overview")
    async def report_overview(
        request: Request,
        date_from: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        date_to: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        queue: str | None = Query(default=None, max_length=32),
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        d_from, d_to = _default_date_range(date_from, date_to)
        return await db.get_report_overview(d_from, d_to, queue or None)

    @app.get("/api/admin/reports/export.csv")
    async def report_export_csv(
        request: Request,
        date_from: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        date_to: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        queue: str | None = Query(default=None, max_length=32),
        _user: str = Depends(require_admin),
    ) -> Response:
        db: Database = request.app.state.db
        d_from, d_to = _default_date_range(date_from, date_to)
        overview = await db.get_report_overview(d_from, d_to, queue or None)
        csv_text = build_queue_report_csv(overview)
        filename = f"3cx-report-{d_from}-bis-{d_to}.csv"
        return Response(
            content=csv_text.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/api/admin/reports/agents")
    async def report_agents_audited(
        request: Request,
        payload: AgentReportRequest,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        """Return per-agent KPIs ONLY after logging mandatory reason into audit_log."""
        db: Database = request.app.state.db
        forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        client_ip = forwarded_for or (request.client.host if request.client else "unknown")

        audit_id = await db.add_audit_log(
            admin_user=admin_user,
            action="view_agent_report",
            reason=payload.reason,
            date_from=payload.date_from,
            date_to=payload.date_to,
            queue_filter=payload.queue or "",
            client_ip=client_ip,
        )
        agents = await db.get_agent_report(
            payload.date_from, payload.date_to, payload.queue or None
        )
        return {
            "audit_id": audit_id,
            "date_from": payload.date_from,
            "date_to": payload.date_to,
            "queue_filter": payload.queue or "",
            "reason": payload.reason,
            "agents": agents,
        }

    @app.get("/api/admin/reports/audit-log")
    async def report_audit_log(
        request: Request,
        _user: str = Depends(require_admin),
    ) -> list[dict[str, Any]]:
        db: Database = request.app.state.db
        return await db.list_audit_logs(limit=100)

    @app.get("/api/admin/reports/schedules", response_model=list[ReportScheduleRecord])
    async def list_schedules(
        request: Request,
        _user: str = Depends(require_admin),
    ) -> list[ReportScheduleRecord]:
        db: Database = request.app.state.db
        return await db.list_report_schedules()

    @app.post(
        "/api/admin/reports/schedules",
        response_model=ReportScheduleRecord,
        status_code=status.HTTP_201_CREATED,
    )
    async def create_schedule(
        request: Request,
        payload: ReportScheduleCreate,
        _user: str = Depends(require_admin),
    ) -> ReportScheduleRecord:
        db: Database = request.app.state.db
        return await db.create_report_schedule(payload)

    @app.delete("/api/admin/reports/schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_schedule(
        request: Request,
        schedule_id: int,
        _user: str = Depends(require_admin),
    ) -> None:
        db: Database = request.app.state.db
        deleted = await db.delete_report_schedule(schedule_id)
        if not deleted:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Zeitplan nicht gefunden.")

    @app.post("/api/admin/reports/schedules/{schedule_id}/run")
    async def run_schedule_now(
        request: Request,
        schedule_id: int,
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        scheduler: ReportScheduler = request.app.state.report_scheduler
        sched = await db.get_report_schedule(schedule_id)
        if sched is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Zeitplan nicht gefunden.")
        try:
            return await scheduler.send_schedule(sched)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Berichtsversand fehlgeschlagen: {exc}",
            )

    # ------------------------------------------------------------------
    # Devices & Security, Routing & Sites, and Extended 3CX Reports
    # ------------------------------------------------------------------

    @app.get("/api/admin/devices-security")
    async def admin_devices_security(
        request: Request, _user: str = Depends(require_admin)
    ) -> dict[str, Any]:
        collector: DataCollector = request.app.state.collector
        raw = collector.data

        # Strictly omit passwords & provisioning links
        sbcs = [
            {
                "name": str(s.get("DisplayName") or s.get("Name") or ""),
                "online": bool(s.get("HasConnection", False)),
                "version": str(s.get("Version") or "—"),
                "security": str(s.get("Security") or "—"),
                "local_ip": str(s.get("LocalIPv4") or ""),
                "public_ip": str(s.get("PublicIP") or ""),
            }
            for s in raw.sbcs
        ]

        devices = []
        for d in raw.sip_devices:
            reg = d.get("Registrar") if isinstance(d.get("Registrar"), dict) else {}
            devices.append(
                {
                    "online": bool(d.get("Online", False)),
                    "vendor": str(reg.get("Vendor") or "—"),
                    "model": str(reg.get("Model") or reg.get("UserAgent") or "—"),
                    "mac": str(reg.get("MAC") or ""),
                    "ip": str(reg.get("IpAddress") or ""),
                    "firmware": str(reg.get("FirmwareVersion") or "—"),
                    "firmware_outdated": bool(reg.get("FirmwareOutdated", False)),
                    "firmware_available": bool(reg.get("FirmwareAvailable", False)),
                }
            )

        blocklist = [
            {
                "id": b.get("Id"),
                "ip": str(b.get("IPAddrMask") or ""),
                "added_by": str(b.get("AddedBy") or ""),
                "expires_at": str(b.get("ExpiresAt") or ""),
                "description": str(b.get("Description") or ""),
            }
            for b in raw.blocklist_recent[:50]
        ]

        blacklist_numbers = [
            {
                "id": str(n.get("Id") or n.get("CallerId") or ""),
                "number": str(n.get("CallerId") or n.get("Id") or ""),
                "description": str(n.get("Description") or ""),
            }
            for n in raw.blacklist_numbers
        ]

        pbx_audit = [
            {
                "time": str(a.get("Timestamp") or a.get("TimeStamp") or a.get("Time") or ""),
                "user": str(a.get("UserName") or a.get("User") or a.get("Source") or ""),
                "action": str(a.get("Action") or a.get("ActionType") or ""),
                "object_type": str(a.get("ObjectType") or ""),
                "object_name": str(a.get("ObjectName") or a.get("Description") or ""),
                "ip": str(a.get("Ip") or a.get("IpAddress") or ""),
            }
            for a in raw.pbx_audit_log[:50]
        ]

        return {
            "sbcs": sorted(sbcs, key=lambda x: (x["online"], x["name"].lower())),
            "devices": sorted(devices, key=lambda x: (x["online"], x["vendor"].lower(), x["model"].lower())),
            "blocklist_total": raw.blocklist_total,
            "blocklist_recent": blocklist,
            "blacklist_numbers": blacklist_numbers,
            "pbx_audit_log": pbx_audit,
        }

    @app.get("/api/admin/routing-sites")
    async def admin_routing_sites(
        request: Request, _user: str = Depends(require_admin)
    ) -> dict[str, Any]:
        collector: DataCollector = request.app.state.collector
        db: Database = request.app.state.db
        raw = collector.data
        saved_states = await db.get_group_states()

        groups = [
            {
                "id": g.get("Id"),
                "number": str(g.get("Number") or ""),
                "name": str(g.get("Name") or ""),
                "hours_mode": str(g.get("CurrentGroupHours") or "Default"),
                "override_holidays": bool(g.get("OverrideHolidays", False)),
                "last_login": str(g.get("LastLoginTime") or ""),
                "saved_state": saved_states.get(str(g.get("Number") or ""), ""),
            }
            for g in raw.groups
            if not str(g.get("Number") or "").upper().startswith("FGRP")
            and not str(g.get("Name") or "").startswith("___FAVORITES___")
        ]

        group_names = {g["number"]: g["name"] for g in groups}

        holidays = [
            {
                "id": h.get("Id"),
                "name": str(h.get("Name") or ""),
                "group": group_names.get(str(h.get("Group") or ""), str(h.get("Group") or "Global")),
                "group_number": str(h.get("Group") or ""),
                "date_from": f"{int(h.get('Day') or 1):02d}.{int(h.get('Month') or 1):02d}."
                + (f"{int(h['Year'])}" if h.get("Year") else ""),
                "date_to": f"{int(h.get('DayEnd') or h.get('Day') or 1):02d}.{int(h.get('MonthEnd') or h.get('Month') or 1):02d}."
                + (f"{int(h['YearEnd'])}" if h.get("YearEnd") else ""),
                "recurrent": bool(h.get("IsRecurrent", False)),
            }
            for h in raw.holidays
        ]

        ring_groups = [
            {
                "number": str(rg.get("Number") or ""),
                "name": str(rg.get("Name") or ""),
                "registered": bool(rg.get("IsRegistered", True)),
                "strategy": str(rg.get("RingStrategy") or ""),
                "ring_time": int(rg.get("RingTime") or 0),
            }
            for rg in raw.ring_groups
        ]

        def _fmt_dest(dest: Any) -> str:
            if not isinstance(dest, dict):
                return "—"
            to = str(dest.get("To") or "")
            num = str(dest.get("Number") or dest.get("External") or "")
            return f"{to} {num}".strip() or "—"

        inbound_rules = [
            {
                "name": str(r.get("RuleName") or ""),
                "did": str(r.get("Data") or r.get("CustomData") or ""),
                "office_dest": _fmt_dest(r.get("OfficeHoursDestination")),
                "out_of_office_dest": _fmt_dest(r.get("OutOfOfficeHoursDestination")),
                "alter_ooo": bool(r.get("AlterDestinationDuringOutOfOfficeHours", False)),
            }
            for r in raw.inbound_rules
        ]

        return {
            "groups": sorted(groups, key=lambda x: x["name"].lower()),
            "holidays": holidays,
            "ring_groups": sorted(ring_groups, key=lambda x: x["number"]),
            "inbound_rules": sorted(inbound_rules, key=lambda x: (x["did"], x["name"])),
        }

    @app.get("/api/admin/reports/extended")
    async def admin_reports_extended(
        request: Request,
        date_from: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        date_to: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        """On-demand native 3CX V20 reports: RingGroups, Queue Callbacks, Failed Callbacks, SLA Breaches."""
        d_from, d_to = _default_date_range(date_from, date_to)
        collector: DataCollector = request.app.state.collector
        token_manager: TokenManager = request.app.state.token_manager

        if settings.mock_mode:
            return {
                "date_from": d_from,
                "date_to": d_to,
                "ring_group_stats": [
                    {"number": "850", "name": "Zentrale Rufgruppe", "total": 48, "answered": 45, "unanswered": 3},
                ],
                "callbacks_count": 6,
                "failed_callbacks_count": 1,
                "sla_breaches_count": 4,
                "sla_breaches": [],
            }

        p_from = f"{d_from}T00:00:00Z"
        p_to = f"{d_to}T23:59:59Z"
        q_dns = ",".join(
            str(q.get("Number", "")).strip()
            for q in collector.data.queues
            if q.get("Number")
        )
        rg_dns = ",".join(
            str(rg.get("Number", "")).strip()
            for rg in collector.data.ring_groups
            if rg.get("Number")
        )

        async def _safe_get(path: str) -> list[dict[str, Any]]:
            try:
                res = await token_manager.request_json("GET", path, timeout=15.0)
                if isinstance(res, dict) and isinstance(res.get("value"), list):
                    return res["value"]
                return res if isinstance(res, list) else []
            except Exception:
                return []

        rg_path = (
            f"/xapi/v1/ReportRingGroupStatistics/Pbx.GetRingGroupStatisticsData("
            f"periodFrom={p_from},periodTo={p_to},ringGroupDns='{rg_dns}')"
        )
        cb_path = (
            f"/xapi/v1/ReportQueueCallbacks/Pbx.GetQueueCallbacksData("
            f"queueDnStr='{q_dns}',startDt={p_from},endDt={p_to})"
        )
        fcb_path = (
            f"/xapi/v1/ReportQueueFailedCallbacks/Pbx.GetQueueFailedCallbacksData("
            f"queueDnStr='{q_dns}',startDt={p_from},endDt={p_to})"
        )
        sla_path = (
            f"/xapi/v1/ReportBreachesSla/Pbx.GetBreachesSlaData("
            f"queueDnStr='{q_dns}',startDt={p_from},endDt={p_to},waitInterval='0:00:30')"
        )

        rg_rows, cb_rows, fcb_rows, sla_rows = await asyncio.gather(
            _safe_get(rg_path) if rg_dns else asyncio.sleep(0, result=[]),
            _safe_get(cb_path) if q_dns else asyncio.sleep(0, result=[]),
            _safe_get(fcb_path) if q_dns else asyncio.sleep(0, result=[]),
            _safe_get(sla_path) if q_dns else asyncio.sleep(0, result=[]),
        )

        rg_stats = [
            {
                "number": str(r.get("Dn") or r.get("RingGroupDn") or ""),
                "name": str(r.get("DnDisplayName") or r.get("DisplayName") or ""),
                "total": int(r.get("TotalCalls") or r.get("CallsCount") or 0),
                "answered": int(r.get("AnsweredCalls") or r.get("AnsweredCount") or 0),
                "unanswered": int(r.get("UnansweredCalls") or r.get("UnansweredCount") or 0),
            }
            for r in rg_rows
        ]

        # Anonymize SLA breaches (keep queue, time, wait — strip caller phone numbers)
        sla_breaches = [
            {
                "queue": str(s.get("QueueDn") or s.get("Dn") or ""),
                "queue_name": str(s.get("QueueDisplayName") or s.get("DisplayName") or ""),
                "time": str(s.get("CallTime") or s.get("Time") or ""),
                "wait": str(s.get("WaitingTime") or s.get("WaitTime") or ""),
            }
            for s in sla_rows[:30]
        ]

        return {
            "date_from": d_from,
            "date_to": d_to,
            "ring_group_stats": rg_stats,
            "callbacks_count": len(cb_rows),
            "failed_callbacks_count": len(fcb_rows),
            "sla_breaches_count": len(sla_rows),
            "sla_breaches": sla_breaches,
        }

    # ------------------------------------------------------------------
    # Security Actions (Blocklist Search/Unblock & Spam Number Block/Unblock)
    # ------------------------------------------------------------------

    @app.get("/api/admin/security/blocklist")
    async def search_blocklist(
        request: Request,
        q: str = Query(default="", max_length=64),
        _user: str = Depends(require_admin),
    ) -> list[dict[str, Any]]:
        collector: DataCollector = request.app.state.collector
        token_manager: TokenManager = request.app.state.token_manager
        needle = q.strip()

        if settings.mock_mode or not needle:
            rows = collector.data.blocklist_recent
            if needle:
                rows = [r for r in rows if needle.lower() in str(r.get("IPAddrMask") or "").lower()]
        else:
            safe_needle = needle.replace("'", "''")
            try:
                res = await token_manager.request_json(
                    "GET",
                    "/xapi/v1/Blocklist",
                    params={"$filter": f"contains(IPAddrMask,'{safe_needle}')", "$top": 50},
                    timeout=12.0,
                )
                rows = res.get("value", []) if isinstance(res, dict) else (res if isinstance(res, list) else [])
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"Blocklist-Suche fehlgeschlagen: {exc}")

        return [
            {
                "id": b.get("Id"),
                "ip": str(b.get("IPAddrMask") or ""),
                "added_by": str(b.get("AddedBy") or ""),
                "expires_at": str(b.get("ExpiresAt") or ""),
                "description": str(b.get("Description") or ""),
            }
            for b in rows[:50]
        ]

    @app.delete("/api/admin/security/blocklist/{entry_id}")
    async def unblock_ip_entry(
        request: Request,
        entry_id: int,
        ip: str = Query(default="", max_length=64),
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        collector: DataCollector = request.app.state.collector
        token_manager: TokenManager = request.app.state.token_manager
        db: Database = request.app.state.db

        if not settings.mock_mode:
            try:
                await token_manager.request_json("DELETE", f"/xapi/v1/Blocklist({entry_id})", timeout=10.0)
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"IP-Entsperrung in 3CX fehlgeschlagen: {exc}")
            await collector.poll_slow_once()

        forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        client_ip = forwarded_for or (request.client.host if request.client else "unknown")
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await db.add_audit_log(
            admin_user=admin_user,
            action="unblock_3cx_ip",
            reason=f"IP aus 3CX-Blocklist entsperrt: {ip or f'ID {entry_id}'} (Id={entry_id})",
            date_from=today_str,
            date_to=today_str,
            queue_filter=ip,
            client_ip=client_ip,
        )
        return {"ok": True, "unblocked_id": entry_id}

    @app.post("/api/admin/security/blacklist-numbers", status_code=status.HTTP_201_CREATED)
    async def add_blacklist_number(
        request: Request,
        payload: BlacklistNumberCreate,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        collector: DataCollector = request.app.state.collector
        token_manager: TokenManager = request.app.state.token_manager
        db: Database = request.app.state.db

        caller_id = payload.caller_id.strip()
        desc = payload.description.strip()
        if not settings.mock_mode:
            try:
                await token_manager.request_json(
                    "POST",
                    "/xapi/v1/BlackListNumbers",
                    json_body={"CallerId": caller_id, "Description": desc},
                    timeout=10.0,
                )
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"Rufnummernsperre in 3CX fehlgeschlagen: {exc}")
            await collector.poll_slow_once()

        forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        client_ip = forwarded_for or (request.client.host if request.client else "unknown")
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await db.add_audit_log(
            admin_user=admin_user,
            action="add_blacklist_number",
            reason=f"Spam-Nummer in 3CX gesperrt: {caller_id}" + (f" ({desc[:80]})" if desc else ""),
            date_from=today_str,
            date_to=today_str,
            queue_filter=caller_id,
            client_ip=client_ip,
        )
        return {"ok": True, "caller_id": caller_id}

    @app.delete("/api/admin/security/blacklist-numbers/{number_id:path}")
    async def remove_blacklist_number(
        request: Request,
        number_id: str,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        collector: DataCollector = request.app.state.collector
        token_manager: TokenManager = request.app.state.token_manager
        db: Database = request.app.state.db

        safe_id = number_id.replace("'", "''")
        if not settings.mock_mode:
            try:
                await token_manager.request_json(
                    "DELETE", f"/xapi/v1/BlackListNumbers('{safe_id}')", timeout=10.0
                )
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"Entfernen der Sperre fehlgeschlagen: {exc}")
            await collector.poll_slow_once()

        forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        client_ip = forwarded_for or (request.client.host if request.client else "unknown")
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await db.add_audit_log(
            admin_user=admin_user,
            action="remove_blacklist_number",
            reason=f"Rufnummernsperre aus 3CX entfernt: {number_id}",
            date_from=today_str,
            date_to=today_str,
            queue_filter=number_id,
            client_ip=client_ip,
        )
        return {"ok": True, "removed": number_id}

    @app.post("/api/admin/security/spam-check")
    async def admin_spam_check(
        request: Request,
        payload: SpamCheckRequest,
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        collector: DataCollector = request.app.state.collector
        http_client: httpx.AsyncClient = request.app.state.http_client

        norm = normalize_phone(payload.number)
        if not norm:
            raise HTTPException(status_code=400, detail="Ungültige Rufnummer.")

        already_blocked = any(
            normalize_phone(str(n.get("CallerId") or n.get("Id") or "")) == norm
            for n in collector.data.blacklist_numbers
        )

        if not payload.force_refresh:
            cached = await db.get_cached_spam_check(norm, max_age_days=settings.spam_cache_days)
            if cached is not None:
                return {
                    **cached,
                    "number": norm,
                    "already_blocked_in_3cx": already_blocked,
                }

        try:
            result = await check_spam_reputation(
                http_client=http_client,
                settings=settings,
                raw_number=norm,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Spam-Check fehlgeschlagen: {exc}")

        if result.get("configured"):
            await db.save_spam_check(norm, str(result.get("provider") or "unknown"), result)

        return {
            **result,
            "number": norm,
            "cached": False,
            "already_blocked_in_3cx": already_blocked,
        }

    # ------------------------------------------------------------------
    # Multi-Country Public Holidays Sync (-> 3CX /xapi/v1/Holidays)
    # ------------------------------------------------------------------

    @app.get("/api/admin/holidays/config")
    async def admin_holidays_config(
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        countries = [
            {"code": c, "name": COUNTRY_NAMES.get(c, c)}
            for c in settings.holiday_country_list
        ]
        return {
            "default_country": settings.default_holiday_country.upper(),
            "countries": countries,
        }

    @app.get("/api/admin/holidays/preview")
    async def admin_holidays_preview(
        request: Request,
        year: int = Query(default=2027, ge=2024, le=2035),
        country: str = Query(default="DE", min_length=2, max_length=2),
        state: str = Query(default="", max_length=16),
        groups: str = Query(default=""),
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        http_client: httpx.AsyncClient = request.app.state.http_client
        collector: DataCollector = request.app.state.collector
        cc = country.strip().upper()
        rc = state.strip().upper()

        target_groups = [g.strip() for g in groups.split(",") if g.strip()]
        try:
            source, items, regions = await fetch_public_holidays(http_client, year, cc, rc)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Feiertags-Webservice nicht erreichbar: {exc}",
            )

        annotated = annotate_with_existing(items, collector.data.holidays, target_groups)
        prompts = sorted(
            {
                str(h.get("HolidayPrompt") or "").strip()
                for h in collector.data.holidays
                if str(h.get("HolidayPrompt") or "").strip()
            }
        )
        return {
            "source": source,
            "year": year,
            "country": cc,
            "country_name": COUNTRY_NAMES.get(cc, cc),
            "state": rc,
            "state_name": BUNDESLAENDER.get(rc, rc or "Landesweit / Nationwide"),
            "regions": regions,
            "available_prompts": prompts,
            "holidays": annotated,
        }

    @app.post("/api/admin/holidays/apply")
    async def admin_holidays_apply(
        request: Request,
        payload: HolidayApplyRequest,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        collector: DataCollector = request.app.state.collector
        token_manager: TokenManager = request.app.state.token_manager
        db: Database = request.app.state.db
        cc = payload.country.strip().upper()
        rc = payload.state.strip().upper()

        result = await push_holidays_to_3cx(
            token_manager=token_manager,
            holidays=[h.model_dump() for h in payload.holidays],
            target_groups=payload.groups,
            existing_3cx=collector.data.holidays,
            holiday_prompt=payload.holiday_prompt,
            mock_mode=settings.mock_mode,
        )

        forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        client_ip = forwarded_for or (request.client.host if request.client else "unknown")
        region_label = f"{cc}-{rc}" if rc else cc
        await db.add_audit_log(
            admin_user=admin_user,
            action="sync_3cx_holidays",
            reason=(
                f"Feiertage {payload.year} ({region_label}) -> "
                f"{len(payload.groups)} Abteilung(en): {result['created']} angelegt, {result['skipped']} übersprungen"
            ),
            date_from=f"{payload.year}-01-01",
            date_to=f"{payload.year}-12-31",
            queue_filter=",".join(payload.groups[:5]),
            client_ip=client_ip,
        )

        if result["created"] > 0 and not settings.mock_mode:
            await collector.poll_slow_once()

        return result

    @app.put("/api/admin/holidays/group-state")
    async def save_group_state(
        request: Request,
        payload: GroupStateUpdate,
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        code = payload.state_code.strip().upper()
        await db.set_group_state(payload.group_number, code)
        return {"ok": True, "group_number": payload.group_number, "state_code": code}

    @app.delete("/api/admin/holidays/{holiday_id}")
    async def delete_3cx_holiday(
        request: Request,
        holiday_id: int,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        collector: DataCollector = request.app.state.collector
        token_manager: TokenManager = request.app.state.token_manager
        db: Database = request.app.state.db

        target = next((h for h in collector.data.holidays if h.get("Id") == holiday_id), None)
        hol_label = f"{target.get('Name', '')} ({target.get('Group', '')})" if target else f"ID {holiday_id}"

        if not settings.mock_mode:
            try:
                await token_manager.request_json("DELETE", f"/xapi/v1/Holidays({holiday_id})", timeout=10.0)
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Löschen in 3CX fehlgeschlagen: {exc}",
                )
            await collector.poll_slow_once()

        forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        client_ip = forwarded_for or (request.client.host if request.client else "unknown")
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await db.add_audit_log(
            admin_user=admin_user,
            action="delete_3cx_holiday",
            reason=f"3CX Feiertag gelöscht: {hol_label} (Id={holiday_id})",
            date_from=today_str,
            date_to=today_str,
            queue_filter=str(target.get("Group") or "") if target else "",
            client_ip=client_ip,
        )
        return {"ok": True, "deleted_id": holiday_id}

    # ------------------------------------------------------------------
    # Active Teamleiter Controls (Agent QueueStatus & Group Hours Override)
    # ------------------------------------------------------------------

    @app.get("/api/admin/team-control/agents")
    async def list_control_agents(
        request: Request, _user: str = Depends(require_admin)
    ) -> list[dict[str, Any]]:
        collector: DataCollector = request.app.state.collector
        raw = collector.data
        users_by_ext = {
            str(u.get("Number") or "").strip(): u
            for u in raw.users
            if u.get("Number")
        }
        agents_map: dict[str, dict[str, Any]] = {}
        for q in raw.queues:
            q_num = str(q.get("Number") or "").strip()
            for qa in q.get("Agents") or []:
                ext = str(qa.get("Number") or "").strip()
                if not ext:
                    continue
                u = users_by_ext.get(ext, {})
                if "QueueStatus" in u:
                    logged_in = str(u.get("QueueStatus") or "").strip().lower() == "loggedin"
                else:
                    logged_in = bool(qa.get("LoggedIn", True))
                if ext not in agents_map:
                    agents_map[ext] = {
                        "user_id": u.get("Id"),
                        "extension": ext,
                        "name": str(u.get("DisplayName") or qa.get("Name") or f"Agent {ext}"),
                        "profile": str(u.get("CurrentProfileName") or "—"),
                        "logged_in": logged_in,
                        "queues": [q_num] if q_num else [],
                    }
                elif q_num and q_num not in agents_map[ext]["queues"]:
                    agents_map[ext]["queues"].append(q_num)
        return sorted(agents_map.values(), key=lambda a: (not a["logged_in"], a["name"].lower()))

    @app.post("/api/admin/team-control/agent-status")
    async def toggle_agent_queue_status(
        request: Request,
        payload: AgentQueueToggleRequest,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        collector: DataCollector = request.app.state.collector
        token_manager: TokenManager = request.app.state.token_manager
        db: Database = request.app.state.db

        user = next(
            (u for u in collector.data.users if str(u.get("Number") or "").strip() == payload.extension),
            None,
        )
        if user is None:
            raise HTTPException(status_code=404, detail=f"Nebenstelle {payload.extension} nicht gefunden.")

        new_status = "LoggedIn" if payload.logged_in else "LoggedOut"
        if not settings.mock_mode:
            user_id = user.get("Id")
            if user_id is None:
                raise HTTPException(status_code=400, detail="Benutzer-ID in 3CX nicht verfügbar.")
            try:
                await token_manager.request_json(
                    "PATCH",
                    f"/xapi/v1/Users({user_id})",
                    json_body={"QueueStatus": new_status},
                    timeout=10.0,
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"3CX QueueStatus-Änderung fehlgeschlagen: {exc}",
                )
            await collector.poll_fast_once()

        forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        client_ip = forwarded_for or (request.client.host if request.client else "unknown")
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await db.add_audit_log(
            admin_user=admin_user,
            action="toggle_agent_queue_status",
            reason=f"Agent {user.get('DisplayName', payload.extension)} (#{payload.extension}) -> {new_status}",
            date_from=today_str,
            date_to=today_str,
            queue_filter=payload.extension,
            client_ip=client_ip,
        )
        return {"ok": True, "extension": payload.extension, "queue_status": new_status}

    @app.post("/api/admin/team-control/group-hours")
    async def override_group_hours(
        request: Request,
        payload: GroupHoursOverrideRequest,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        collector: DataCollector = request.app.state.collector
        token_manager: TokenManager = request.app.state.token_manager
        db: Database = request.app.state.db

        grp = next(
            (g for g in collector.data.groups if str(g.get("Number") or "").strip() == payload.group_number),
            None,
        )
        if grp is None:
            raise HTTPException(status_code=404, detail=f"Abteilung {payload.group_number} nicht gefunden.")

        if not settings.mock_mode:
            grp_id = grp.get("Id")
            if grp_id is None:
                raise HTTPException(status_code=400, detail="Abteilungs-ID in 3CX nicht verfügbar.")
            try:
                await token_manager.request_json(
                    "PATCH",
                    f"/xapi/v1/Groups({grp_id})",
                    json_body={"CurrentGroupHours": payload.mode},
                    timeout=10.0,
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"3CX Geschäftszeiten-Override fehlgeschlagen: {exc}",
                )
            await collector.poll_slow_once()

        forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        client_ip = forwarded_for or (request.client.host if request.client else "unknown")
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await db.add_audit_log(
            admin_user=admin_user,
            action="override_group_hours",
            reason=f"Standort {grp.get('Name', payload.group_number)} ({payload.group_number}) -> Modus {payload.mode}",
            date_from=today_str,
            date_to=today_str,
            queue_filter=payload.group_number,
            client_ip=client_ip,
        )
        return {"ok": True, "group_number": payload.group_number, "mode": payload.mode}

    # ------------------------------------------------------------------
    # Encrypted App Settings (Fernet at rest, PBKDF2 Admin Pass, Hot-Reload)
    # ------------------------------------------------------------------

    @app.get("/api/admin/settings")
    async def get_admin_settings(
        request: Request, _user: str = Depends(require_admin)
    ) -> dict[str, Any]:
        """Return editable settings — NEVER exposes plaintext API keys, webhooks, or passwords."""
        return {
            "threecx_url": settings.threecx_url,
            "threecx_client_id": settings.threecx_client_id,
            "has_threecx_api_key": bool(settings.threecx_api_key),
            "mock_mode": settings.mock_mode,
            "verify_ssl": settings.verify_ssl,
            "has_system_alert_webhook": bool(settings.system_alert_webhook_url),
            "system_alert_cooldown_sec": settings.system_alert_cooldown_sec,
            "backup_max_age_hours": settings.backup_max_age_hours,
            "spam_provider": settings.spam_provider,
            "has_spam_api_key": bool(settings.spam_api_key),
            "spam_partner_id": settings.spam_partner_id,
            "spam_default_country": settings.spam_default_country,
            "spam_cache_days": settings.spam_cache_days,
            "holiday_countries": settings.holiday_countries,
            "default_holiday_country": settings.default_holiday_country,
            "admin_user": settings.admin_user,
            "has_custom_admin_pass": bool(getattr(request.app.state, "admin_pass_hash", "")),
        }

    @app.put("/api/admin/settings")
    async def update_admin_settings(
        request: Request,
        payload: AppSettingsUpdate,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        db: Database = request.app.state.db
        vault: SecretVault = request.app.state.vault
        token_manager: TokenManager = request.app.state.token_manager
        collector: DataCollector = request.app.state.collector

        to_store: list[tuple[str, str, bool]] = []
        changed_keys: list[str] = []
        threecx_changed = False

        plain_fields = [
            "threecx_url",
            "threecx_client_id",
            "mock_mode",
            "verify_ssl",
            "system_alert_cooldown_sec",
            "backup_max_age_hours",
            "spam_provider",
            "spam_partner_id",
            "spam_default_country",
            "spam_cache_days",
            "holiday_countries",
            "default_holiday_country",
            "admin_user",
        ]
        for field_name in plain_fields:
            val = getattr(payload, field_name)
            if val is None:
                continue
            if field_name == "threecx_url":
                val = str(val).strip().rstrip("/")
            elif isinstance(val, str):
                val = val.strip()
            setattr(settings, field_name, val)
            to_store.append((field_name, str(val).lower() if isinstance(val, bool) else str(val), False))
            changed_keys.append(field_name)
            if field_name in {"threecx_url", "threecx_client_id", "mock_mode", "verify_ssl"}:
                threecx_changed = True

        # Encrypted secret fields (only overwrite when non-empty)
        if payload.threecx_api_key and payload.threecx_api_key.strip():
            sec = payload.threecx_api_key.strip()
            settings.threecx_api_key = sec
            to_store.append(("threecx_api_key", vault.encrypt(sec), True))
            changed_keys.append("threecx_api_key(encrypted)")
            threecx_changed = True

        if payload.spam_api_key and payload.spam_api_key.strip():
            sec = payload.spam_api_key.strip()
            settings.spam_api_key = sec
            to_store.append(("spam_api_key", vault.encrypt(sec), True))
            changed_keys.append("spam_api_key(encrypted)")

        if payload.clear_system_alert_webhook:
            settings.system_alert_webhook_url = ""
            to_store.append(("system_alert_webhook_url", "", True))
            changed_keys.append("system_alert_webhook_url(cleared)")
        elif payload.system_alert_webhook_url and payload.system_alert_webhook_url.strip():
            wh = payload.system_alert_webhook_url.strip()
            if not (wh.startswith("http://") or wh.startswith("https://")):
                raise HTTPException(status_code=400, detail="Webhook-URL muss mit http:// oder https:// beginnen.")
            settings.system_alert_webhook_url = wh
            to_store.append(("system_alert_webhook_url", vault.encrypt(wh), True))
            changed_keys.append("system_alert_webhook_url(encrypted)")

        # PBKDF2-hashed admin password
        if payload.admin_pass and payload.admin_pass.strip():
            pw_hash = hash_password(payload.admin_pass.strip())
            request.app.state.admin_pass_hash = pw_hash
            to_store.append(("admin_pass_hash", pw_hash, False))
            changed_keys.append("admin_pass(pbkdf2)")

        if to_store:
            await db.set_app_settings(to_store)

        if threecx_changed:
            await token_manager.invalidate_token()
            collector._data.mock_mode = settings.mock_mode
            if settings.mock_mode and collector._mock is None:
                from app.collector import MockDataGenerator
                collector._mock = MockDataGenerator()
            await collector.poll_fast_once()

        forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        client_ip = forwarded_for or (request.client.host if request.client else "unknown")
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await db.add_audit_log(
            admin_user=admin_user,
            action="update_app_settings",
            reason=f"Einstellungen aktualisiert: {', '.join(changed_keys) or 'keine Änderungen'}",
            date_from=today_str,
            date_to=today_str,
            queue_filter="settings",
            client_ip=client_ip,
        )
        return {"ok": True, "updated": changed_keys}

    @app.post("/api/admin/settings/test-3cx")
    async def test_3cx_settings(
        request: Request,
        payload: Test3cxConnectionRequest,
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        url = (payload.threecx_url or settings.threecx_url).strip().rstrip("/")
        client_id = (payload.threecx_client_id or settings.threecx_client_id).strip()
        api_key = (payload.threecx_api_key or settings.threecx_api_key).strip()
        verify = settings.verify_ssl if payload.verify_ssl is None else payload.verify_ssl

        if not url or not client_id or not api_key:
            raise HTTPException(status_code=400, detail="URL, Client-ID und API-Key erforderlich.")

        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(verify=verify, timeout=10.0) as test_client:
                tok_r = await test_client.post(
                    f"{url}/connect/token",
                    data={
                        "grant_type": "client_credentials",
                        "client_id": client_id,
                        "client_secret": api_key,
                    },
                )
                tok_r.raise_for_status()
                tok = tok_r.json().get("access_token")
                if not tok:
                    raise RuntimeError("Kein access_token erhalten.")
                st_r = await test_client.get(
                    f"{url}/xapi/v1/SystemStatus",
                    headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
                )
                st_r.raise_for_status()
                st = st_r.json()
                latency_ms = int((time.monotonic() - t0) * 1000)
                return {
                    "ok": True,
                    "version": str(st.get("Version") or "—"),
                    "trunks_registered": int(st.get("TrunksRegistered") or 0),
                    "trunks_total": int(st.get("TrunksTotal") or 0),
                    "latency_ms": latency_ms,
                }
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"3CX-Verbindungstest fehlgeschlagen: {exc}")

    @app.post("/api/admin/settings/test-health-webhook")
    async def test_health_webhook(
        request: Request,
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        wh = settings.system_alert_webhook_url.strip()
        if not wh:
            raise HTTPException(status_code=400, detail="Kein IT-Health-Webhook gespeichert.")
        http_client: httpx.AsyncClient = request.app.state.http_client
        payload = {
            "title": "SwitchBoard IT-Health Test-Alert",
            "text": "Verbindungstest des 24/7 IT-Health-Webhooks erfolgreich.",
            "test": True,
        }
        try:
            resp = await http_client.post(wh, json=payload, timeout=5.0)
            return {"ok": resp.is_success, "status_code": resp.status_code}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Webhook-Test fehlgeschlagen: {exc}")

    return app


app = create_app()
