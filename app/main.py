"""FastAPI application entry point for the 3CX V20 Wallboard."""

from __future__ import annotations

import asyncio
import base64
import csv
import io
import logging
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aiosqlite
import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.auth import TokenManager
from app.auth_db import AuthDatabase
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
    ContactCsvImportRequest,
    ContactPayload,
    GroupHoursOverrideRequest,
    GroupStateUpdate,
    HolidayApplyRequest,
    LoginRequest,
    ReportScheduleCreate,
    ReportScheduleRecord,
    SpamCheckRequest,
    SwitchTenantRequest,
    TenantCreate,
    TenantUpdate,
    Test3cxConnectionRequest,
    UserCreate,
    UserProfileUpdateRequest,
    UserUpdate,
)
from app.spam import check_spam_reputation, normalize_phone
from app.tenants import TenantManager, TenantRuntime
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
from app.security import (
    AuthRateLimiter,
    sanitize_blacklist_number_id,
    sanitize_csv_cell,
    validate_outbound_url,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
SESSION_COOKIE_NAME = "sb_session"


@dataclass
class AuthContext:
    user: dict[str, Any]
    tenant: dict[str, Any]
    runtime: TenantRuntime
    session_token: str | None = None


def _public_user(u: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": u["id"],
        "tenant_id": u["tenant_id"],
        "username": u["username"],
        "display_name": u["display_name"],
        "role": u["role"],
        "active": u["active"],
        "created_at": u["created_at"],
        "last_login_at": u["last_login_at"],
    }


def _is_secure_request(request: Request) -> bool:
    xfp = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return xfp == "https" or request.url.scheme == "https"


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    """Application factory (enables clean testing with isolated settings/DB)."""
    base_settings = custom_settings or get_settings()
    configure_logging(base_settings.log_level)
    logger = logging.getLogger("app.main")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        data_dir = Path(base_settings.database_path).parent
        data_dir.mkdir(parents=True, exist_ok=True)

        key_file = data_dir / ".master.key"
        vault = SecretVault(base_settings.app_secret_key, key_file)
        ext_http_client = httpx.AsyncClient(verify=True)

        auth_db = AuthDatabase(data_dir / "auth.db")
        await auth_db.connect()

        tenant_manager = TenantManager(
            base_settings=base_settings,
            auth_db=auth_db,
            vault=vault,
            ext_http_client=ext_http_client,
        )
        await tenant_manager.start_all()

        app.state.base_settings = base_settings
        app.state.vault = vault
        app.state.http_client = ext_http_client
        app.state.auth_db = auth_db
        app.state.tenant_manager = tenant_manager

        default_rt = tenant_manager.default_runtime()
        if default_rt:
            boards = await default_rt.db.list_boards()
            if boards:
                logger.info(
                    "SwitchBoard Multi-Tenant ready (%d active tenant(s)) -> Login: http://localhost:%s/login | Default Kiosk: /board/%s",
                    len(tenant_manager.all_runtimes()),
                    base_settings.port,
                    boards[0].slug,
                )

        try:
            yield
        finally:
            await tenant_manager.stop_all()
            await auth_db.close()
            await ext_http_client.aclose()
            logger.info("SwitchBoard shutdown complete.")

    app = FastAPI(
        title="SwitchBoard",
        version="2.0.0",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    auth_limiter = AuthRateLimiter(max_failures=10, window_seconds=60.0)

    @app.middleware("http")
    async def security_and_csrf_middleware(request: Request, call_next):
        # CSRF protection for all state-changing admin & auth API endpoints
        if request.url.path.startswith(("/api/admin/", "/api/auth/")) and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if sec_fetch_site and sec_fetch_site not in {"same-origin", "none"}:
                logger.warning("CSRF blocked %s %s (sec-fetch-site=%s)", request.method, request.url.path, sec_fetch_site)
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": "Cross-Site-Anfrage blockiert (CSRF-Schutz)."},
                )
            origin = (request.headers.get("origin") or "").strip()
            if origin:
                origin_host = urlparse(origin).netloc.lower()
                req_host = (request.headers.get("host") or request.url.netloc).lower()
                if origin_host and req_host and origin_host != req_host:
                    logger.warning("CSRF blocked %s %s (origin=%s host=%s)", request.method, request.url.path, origin_host, req_host)
                    return JSONResponse(
                        status_code=status.HTTP_403_FORBIDDEN,
                        content={"detail": "Ungültiger Origin-Header (CSRF-Schutz)."},
                    )
            has_xrw = bool((request.headers.get("x-requested-with") or "").strip())
            content_type = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
            if not has_xrw and content_type != "application/json":
                logger.warning("CSRF blocked %s %s (missing X-Requested-With and content-type=%s)", request.method, request.url.path, content_type)
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": "CSRF-Schutz: Bitte Seite neu laden (Strg+F5) oder JSON/X-Requested-With senden."},
                )

        response = await call_next(request)
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
        )
        return response

    async def _resolve_auth_context(request: Request) -> AuthContext | None:
        auth_db: AuthDatabase = request.app.state.auth_db
        tm: TenantManager = request.app.state.tenant_manager
        client_key = request.client.host if request.client else "unknown"

        # 1. Cookie session authentication (primary for browser UI)
        raw_cookie = request.cookies.get(SESSION_COOKIE_NAME, "").strip()
        if raw_cookie:
            res = await auth_db.get_session(raw_cookie)
            if res is not None:
                sess, user = res
                if user["role"] == "superadmin":
                    target_tid = sess.get("active_tenant_id") or user.get("tenant_id")
                    rt = tm.get_runtime(target_tid) if target_tid else tm.default_runtime()
                    if rt is None:
                        rt = tm.default_runtime()
                else:
                    target_tid = user.get("tenant_id")
                    rt = tm.get_runtime(target_tid) if target_tid else None
                if rt is None:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Zugeordneter Mandant ist deaktiviert oder nicht verfügbar.",
                    )
                return AuthContext(user=user, tenant=rt.tenant, runtime=rt, session_token=raw_cookie)

        # 2. HTTP Basic Auth fallback (for API clients & automated tests)
        auth_header = (request.headers.get("authorization") or "").strip()
        if auth_header.lower().startswith("basic "):
            if auth_limiter.is_blocked(client_key):
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Zu viele fehlgeschlagene Anmeldeversuche. Bitte 60 Sekunden warten.",
                    headers={"Retry-After": "60"},
                )
            try:
                decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
                username, password = decoded.split(":", 1)
            except Exception:
                auth_limiter.record_failure(client_key)
                return None
            if len(username) > 128 or len(password) > 256:
                auth_limiter.record_failure(client_key)
                return None
            user = await auth_db.get_user_by_username(username)
            if user is None or not user["active"] or not verify_password(password, user["password_hash"]):
                auth_limiter.record_failure(client_key)
                return None
            auth_limiter.reset(client_key)

            if user["role"] == "superadmin":
                hdr_slug = (request.headers.get("x-tenant-slug") or "").strip().lower()
                if hdr_slug:
                    rt = tm.get_runtime_by_slug(hdr_slug)
                else:
                    tid = user.get("tenant_id")
                    rt = tm.get_runtime(tid) if tid else tm.default_runtime()
                    if rt is None:
                        rt = tm.default_runtime()
            else:
                tid = user.get("tenant_id")
                rt = tm.get_runtime(tid) if tid else None
            if rt is None:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Zugeordneter Mandant ist deaktiviert oder nicht verfügbar.",
                )
            return AuthContext(user=user, tenant=rt.tenant, runtime=rt, session_token=None)

        return None

    async def require_admin(request: Request) -> str:
        """Require any authenticated user (superadmin, admin, or teamlead) and bind tenant runtime."""
        ctx = await _resolve_auth_context(request)
        if ctx is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Anmeldung erforderlich.",
            )
        request.state.auth = ctx
        request.state.rt = ctx.runtime
        ctx.runtime.touch_admin_activity()
        return ctx.user["username"]

    async def require_tenant_admin(request: Request) -> str:
        """Require tenant admin or superadmin (blocks teamlead from settings & user management)."""
        user_name = await require_admin(request)
        ctx: AuthContext = request.state.auth
        if ctx.user["role"] not in {"superadmin", "admin"}:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Diese Funktion erfordert Mandanten-Admin-Rechte.",
            )
        return user_name

    async def require_superadmin(request: Request) -> str:
        """Require superadmin role (for tenant management & switching)."""
        user_name = await require_admin(request)
        ctx: AuthContext = request.state.auth
        if ctx.user["role"] != "superadmin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Diese Funktion erfordert Super-Admin-Rechte.",
            )
        return user_name

    async def verify_board_access(
        rt: TenantRuntime, board_slug: str, key: str
    ) -> BoardRecord:
        board = await rt.db.get_board_by_slug(board_slug)
        if board is None or not secrets.compare_digest(board.read_only_token, key):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Ungültiges Board oder fehlender/falscher Zugriffsschlüssel.",
            )
        return board

    def _kiosk_forbidden_html() -> HTMLResponse:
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

    # ------------------------------------------------------------------
    # Public / Auth / Multi-Tenant Kiosk Routes
    # ------------------------------------------------------------------

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse(url="/admin", status_code=status.HTTP_302_FOUND)

    @app.get("/login", include_in_schema=False, response_model=None)
    async def serve_login(request: Request):
        try:
            ctx = await _resolve_auth_context(request)
        except HTTPException:
            ctx = None
        if ctx is not None:
            return RedirectResponse(url="/admin", status_code=status.HTTP_302_FOUND)
        return FileResponse(TEMPLATES_DIR / "login.html")

    @app.post("/api/auth/login")
    async def api_login(request: Request, payload: LoginRequest) -> JSONResponse:
        auth_db: AuthDatabase = request.app.state.auth_db
        tm: TenantManager = request.app.state.tenant_manager
        client_key = request.client.host if request.client else "unknown"

        if auth_limiter.is_blocked(client_key):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Zu viele fehlgeschlagene Anmeldeversuche. Bitte 60 Sekunden warten.",
                headers={"Retry-After": "60"},
            )

        user = await auth_db.get_user_by_username(payload.username)
        if user is None or not user["active"] or not verify_password(payload.password, user["password_hash"]):
            auth_limiter.record_failure(client_key)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Benutzername oder Passwort ungültig.",
            )

        if user["role"] == "superadmin":
            tid = user.get("tenant_id")
            rt = tm.get_runtime(tid) if tid else tm.default_runtime()
            if rt is None:
                rt = tm.default_runtime()
        else:
            tid = user.get("tenant_id")
            rt = tm.get_runtime(tid) if tid else None

        if rt is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Dein Mandant ist derzeit deaktiviert. Bitte wende dich an den Administrator.",
            )

        auth_limiter.reset(client_key)
        await auth_db.touch_last_login(user["id"])
        raw_token = await auth_db.create_session(
            user_id=user["id"],
            active_tenant_id=rt.tenant["id"],
            client_ip=client_key,
            ttl_hours=12,
        )
        resp = JSONResponse(
            content={
                "ok": True,
                "user": _public_user(user),
                "tenant": {"id": rt.tenant["id"], "slug": rt.tenant["slug"], "name": rt.tenant["name"]},
            }
        )
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=raw_token,
            httponly=True,
            samesite="lax",
            secure=_is_secure_request(request),
            max_age=12 * 3600,
            path="/",
        )
        return resp

    @app.post("/api/auth/logout")
    async def api_logout(request: Request) -> JSONResponse:
        auth_db: AuthDatabase = request.app.state.auth_db
        raw_cookie = request.cookies.get(SESSION_COOKIE_NAME, "").strip()
        if raw_cookie:
            await auth_db.delete_session(raw_cookie)
        resp = JSONResponse(content={"ok": True})
        resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return resp

    @app.get("/api/auth/me")
    async def api_auth_me(request: Request, _user: str = Depends(require_admin)) -> dict[str, Any]:
        ctx: AuthContext = request.state.auth
        auth_db: AuthDatabase = request.app.state.auth_db
        tenants_out: list[dict[str, Any]] = []
        if ctx.user["role"] == "superadmin":
            for t in await auth_db.list_tenants():
                if t["active"]:
                    tenants_out.append({"id": t["id"], "slug": t["slug"], "name": t["name"]})
        else:
            tenants_out = [{"id": ctx.tenant["id"], "slug": ctx.tenant["slug"], "name": ctx.tenant["name"]}]
        return {
            "user": _public_user(ctx.user),
            "tenant": {"id": ctx.tenant["id"], "slug": ctx.tenant["slug"], "name": ctx.tenant["name"]},
            "tenants": tenants_out,
            "ui_language": ctx.runtime.settings.ui_language or "de",
        }

    @app.post("/api/auth/switch-tenant")
    async def api_switch_tenant(
        request: Request,
        payload: SwitchTenantRequest,
        _user: str = Depends(require_superadmin),
    ) -> dict[str, Any]:
        ctx: AuthContext = request.state.auth
        auth_db: AuthDatabase = request.app.state.auth_db
        tm: TenantManager = request.app.state.tenant_manager
        rt = tm.get_runtime(payload.tenant_id)
        if rt is None:
            raise HTTPException(status_code=404, detail="Mandant nicht gefunden oder deaktiviert.")
        if ctx.session_token:
            await auth_db.set_session_tenant(ctx.session_token, rt.tenant["id"])
        return {
            "ok": True,
            "tenant": {"id": rt.tenant["id"], "slug": rt.tenant["slug"], "name": rt.tenant["name"]},
        }

    @app.get("/health")
    async def health(request: Request) -> dict[str, Any]:
        tm: TenantManager = request.app.state.tenant_manager
        rt = tm.default_runtime()
        return {
            "status": "ok",
            "pbx_connected": rt.collector.data.pbx_connected if rt else False,
            "mock_mode": rt.settings.mock_mode if rt else base_settings.mock_mode,
            "sse_clients": tm.total_sse_clients(),
            "tenants_active": len(tm.all_runtimes()),
        }

    async def _serve_tenant_wallboard(rt: TenantRuntime | None, board_slug: str, key: str):
        if rt is None:
            return _kiosk_forbidden_html()
        board = await rt.db.get_board_by_slug(board_slug)
        if board is None or not key or not secrets.compare_digest(board.read_only_token, key):
            return _kiosk_forbidden_html()
        return FileResponse(TEMPLATES_DIR / "wallboard.html")

    async def _stream_tenant_board(rt: TenantRuntime | None, board_slug: str, key: str) -> StreamingResponse:
        if rt is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Ungültiger Mandant.")
        board = await verify_board_access(rt, board_slug, key)
        if not rt.broadcaster.can_accept(board.slug):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Maximale Anzahl gleichzeitiger Wallboard-Streams erreicht.",
            )
        initial_state = await rt.engine.build_board_state(board, rt.collector.data)
        return StreamingResponse(
            rt.broadcaster.subscribe(board.slug, initial_state=initial_state),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/board/{board_slug}", response_model=None)
    async def serve_wallboard(
        request: Request,
        board_slug: str,
        key: str = Query(default=""),
    ):
        tm: TenantManager = request.app.state.tenant_manager
        return await _serve_tenant_wallboard(tm.default_runtime(), board_slug, key)

    @app.get("/t/{tenant_slug}/board/{board_slug}", response_model=None)
    async def serve_tenant_wallboard(
        request: Request,
        tenant_slug: str,
        board_slug: str,
        key: str = Query(default=""),
    ):
        tm: TenantManager = request.app.state.tenant_manager
        return await _serve_tenant_wallboard(tm.get_runtime_by_slug(tenant_slug), board_slug, key)

    @app.get("/api/stream/{board_slug}")
    async def stream_board(
        request: Request,
        board_slug: str,
        key: str = Query(..., min_length=1),
    ) -> StreamingResponse:
        tm: TenantManager = request.app.state.tenant_manager
        return await _stream_tenant_board(tm.default_runtime(), board_slug, key)

    @app.get("/api/t/{tenant_slug}/stream/{board_slug}")
    async def stream_tenant_board(
        request: Request,
        tenant_slug: str,
        board_slug: str,
        key: str = Query(..., min_length=1),
    ) -> StreamingResponse:
        tm: TenantManager = request.app.state.tenant_manager
        return await _stream_tenant_board(tm.get_runtime_by_slug(tenant_slug), board_slug, key)

    # ------------------------------------------------------------------
    # Admin UI & Multi-Tenant Management (Session Cookie + Basic Fallback)
    # ------------------------------------------------------------------

    @app.get("/admin", include_in_schema=False, response_model=None)
    async def serve_admin(request: Request):
        try:
            ctx = await _resolve_auth_context(request)
        except HTTPException:
            ctx = None
        if ctx is None:
            return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
        return FileResponse(TEMPLATES_DIR / "admin.html")

    # Super-Admin: Tenant CRUD
    @app.get("/api/admin/tenants")
    async def list_tenants_admin(
        request: Request, _user: str = Depends(require_superadmin)
    ) -> list[dict[str, Any]]:
        auth_db: AuthDatabase = request.app.state.auth_db
        tm: TenantManager = request.app.state.tenant_manager
        tenants = await auth_db.list_tenants()
        users = await auth_db.list_users()
        out = []
        for t in tenants:
            rt = tm.get_runtime(t["id"])
            boards_count = len(await rt.db.list_boards()) if rt else 0
            out.append(
                {
                    "id": t["id"],
                    "slug": t["slug"],
                    "name": t["name"],
                    "active": t["active"],
                    "created_at": t["created_at"],
                    "pbx_connected": rt.collector.data.pbx_connected if rt else False,
                    "mock_mode": rt.settings.mock_mode if rt else True,
                    "threecx_url": rt.settings.threecx_url if rt else "",
                    "boards_count": boards_count,
                    "sse_clients": rt.broadcaster.subscriber_count() if rt else 0,
                    "users_count": sum(1 for u in users if u["tenant_id"] == t["id"]),
                }
            )
        return out

    @app.post("/api/admin/tenants", status_code=status.HTTP_201_CREATED)
    async def create_tenant_admin(
        request: Request,
        payload: TenantCreate,
        _user: str = Depends(require_superadmin),
    ) -> dict[str, Any]:
        auth_db: AuthDatabase = request.app.state.auth_db
        tm: TenantManager = request.app.state.tenant_manager
        vault: SecretVault = request.app.state.vault

        if payload.threecx_url.strip():
            try:
                validate_outbound_url(payload.threecx_url.strip(), allow_private_lan=True, resolve_dns=False)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))

        db_path = tm.new_tenant_db_path(payload.slug)
        try:
            tenant = await auth_db.create_tenant(slug=payload.slug, name=payload.name, db_path=db_path)
        except aiosqlite.IntegrityError:
            raise HTTPException(status_code=409, detail=f"Mandant '{payload.slug}' existiert bereits.")

        # Seed initial tenant settings before starting runtime
        init_db = Database(db_path)
        await init_db.connect()
        try:
            init_pairs: list[tuple[str, str, bool]] = [
                ("mock_mode", "true" if payload.mock_mode else "false", False),
            ]
            if payload.threecx_url.strip():
                init_pairs.append(("threecx_url", payload.threecx_url.strip().rstrip("/"), False))
            if payload.threecx_client_id.strip():
                init_pairs.append(("threecx_client_id", payload.threecx_client_id.strip(), False))
            if payload.threecx_api_key.strip():
                init_pairs.append(("threecx_api_key", vault.encrypt(payload.threecx_api_key.strip()), True))
            await init_db.set_app_settings(init_pairs)
        finally:
            await init_db.close()

        # Optional initial tenant admin user
        if payload.admin_username.strip() and payload.admin_password.strip():
            if len(payload.admin_password.strip()) < 6:
                raise HTTPException(status_code=400, detail="Admin-Passwort muss mind. 6 Zeichen haben.")
            try:
                await auth_db.create_user(
                    username=payload.admin_username.strip().lower(),
                    display_name=f"{payload.name} Admin",
                    password_hash=hash_password(payload.admin_password.strip()),
                    role="admin",
                    tenant_id=tenant["id"],
                )
            except aiosqlite.IntegrityError:
                pass

        await tm.start_tenant(tenant)
        return tenant

    @app.patch("/api/admin/tenants/{tenant_id}")
    async def update_tenant_admin(
        request: Request,
        tenant_id: int,
        payload: TenantUpdate,
        _user: str = Depends(require_superadmin),
    ) -> dict[str, Any]:
        auth_db: AuthDatabase = request.app.state.auth_db
        tm: TenantManager = request.app.state.tenant_manager
        existing = await auth_db.get_tenant(tenant_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Mandant nicht gefunden.")
        if existing["slug"] == "default" and payload.active is False:
            raise HTTPException(status_code=400, detail="Der Standard-Mandant kann nicht deaktiviert werden.")
        updated = await auth_db.update_tenant(tenant_id, name=payload.name, active=payload.active)
        assert updated is not None
        if updated["active"]:
            await tm.start_tenant(updated)
        else:
            await tm.stop_tenant(tenant_id)
        return updated

    @app.delete("/api/admin/tenants/{tenant_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_tenant_admin(
        request: Request,
        tenant_id: int,
        _user: str = Depends(require_superadmin),
    ) -> None:
        auth_db: AuthDatabase = request.app.state.auth_db
        tm: TenantManager = request.app.state.tenant_manager
        existing = await auth_db.get_tenant(tenant_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Mandant nicht gefunden.")
        if existing["slug"] == "default":
            raise HTTPException(status_code=400, detail="Der Standard-Mandant kann nicht gelöscht werden.")
        await tm.stop_tenant(tenant_id)
        await auth_db.delete_tenant(tenant_id)
        try:
            db_file = Path(existing["db_path"])
            for suffix in ("", "-wal", "-shm"):
                p = Path(str(db_file) + suffix)
                if p.exists():
                    p.unlink()
        except OSError:
            pass

    # Tenant Admin & Super-Admin: User Management
    @app.get("/api/admin/users")
    async def list_users_admin(
        request: Request,
        all_tenants: bool = Query(default=False),
        _user: str = Depends(require_tenant_admin),
    ) -> list[dict[str, Any]]:
        ctx: AuthContext = request.state.auth
        auth_db: AuthDatabase = request.app.state.auth_db
        if ctx.user["role"] == "superadmin" and all_tenants:
            users = await auth_db.list_users()
        else:
            users = await auth_db.list_users(tenant_id=ctx.tenant["id"])
        return [_public_user(u) for u in users]

    @app.post("/api/admin/users", status_code=status.HTTP_201_CREATED)
    async def create_user_admin(
        request: Request,
        payload: UserCreate,
        _user: str = Depends(require_tenant_admin),
    ) -> dict[str, Any]:
        ctx: AuthContext = request.state.auth
        auth_db: AuthDatabase = request.app.state.auth_db
        if ctx.user["role"] != "superadmin":
            if payload.role == "superadmin":
                raise HTTPException(status_code=403, detail="Nur Super-Admins dürfen Super-Admin-Konten anlegen.")
            target_tid = ctx.tenant["id"]
        else:
            target_tid = payload.tenant_id if payload.tenant_id is not None else ctx.tenant["id"]
        try:
            created = await auth_db.create_user(
                username=payload.username,
                display_name=payload.display_name or payload.username,
                password_hash=hash_password(payload.password),
                role=payload.role,
                tenant_id=target_tid,
            )
        except aiosqlite.IntegrityError:
            raise HTTPException(status_code=409, detail=f"Benutzername '{payload.username}' existiert bereits.")
        return _public_user(created)

    @app.patch("/api/admin/users/{user_id}")
    async def update_user_admin(
        request: Request,
        user_id: int,
        payload: UserUpdate,
        _user: str = Depends(require_tenant_admin),
    ) -> dict[str, Any]:
        ctx: AuthContext = request.state.auth
        auth_db: AuthDatabase = request.app.state.auth_db
        target = await auth_db.get_user(user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="Benutzer nicht gefunden.")
        if ctx.user["role"] != "superadmin":
            if target["tenant_id"] != ctx.tenant["id"] or target["role"] == "superadmin":
                raise HTTPException(status_code=403, detail="Kein Zugriff auf diesen Benutzer.")
            if payload.role == "superadmin":
                raise HTTPException(status_code=403, detail="Nur Super-Admins dürfen Super-Admin-Rechte vergeben.")
        if user_id == ctx.user["id"] and payload.active is False:
            raise HTTPException(status_code=400, detail="Du kannst deinen eigenen Account nicht deaktivieren.")
        pw_hash = hash_password(payload.password) if payload.password else None
        updated = await auth_db.update_user(
            user_id,
            display_name=payload.display_name,
            password_hash=pw_hash,
            role=payload.role,
            active=payload.active,
            tenant_id=payload.tenant_id if ctx.user["role"] == "superadmin" else None,
            update_tenant=(ctx.user["role"] == "superadmin" and payload.tenant_id is not None),
        )
        assert updated is not None
        if payload.active is False or pw_hash is not None:
            await auth_db.delete_user_sessions(user_id)
        return _public_user(updated)

    @app.delete("/api/admin/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_user_admin(
        request: Request,
        user_id: int,
        _user: str = Depends(require_tenant_admin),
    ) -> None:
        ctx: AuthContext = request.state.auth
        auth_db: AuthDatabase = request.app.state.auth_db
        if user_id == ctx.user["id"]:
            raise HTTPException(status_code=400, detail="Du kannst deinen eigenen Account nicht löschen.")
        target = await auth_db.get_user(user_id)
        if target is None:
            raise HTTPException(status_code=404, detail="Benutzer nicht gefunden.")
        if ctx.user["role"] != "superadmin" and (
            target["tenant_id"] != ctx.tenant["id"] or target["role"] == "superadmin"
        ):
            raise HTTPException(status_code=403, detail="Kein Zugriff auf diesen Benutzer.")
        await auth_db.delete_user(user_id)

    @app.get("/api/admin/status")
    async def admin_status(
        request: Request, _user: str = Depends(require_admin)
    ) -> dict[str, Any]:
        rt: TenantRuntime = request.state.rt
        collector = rt.collector
        broadcaster = rt.broadcaster
        return {
            "pbx_connected": collector.data.pbx_connected,
            "mock_mode": rt.settings.mock_mode,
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
        collector: DataCollector = request.state.rt.collector
        broadcaster: SSEBroadcaster = request.state.rt.broadcaster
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
            "mock_mode": request.state.rt.settings.mock_mode,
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
            "backup_max_age_hours": request.state.rt.settings.backup_max_age_hours,
            "system_alert_webhook_configured": bool(request.state.rt.settings.system_alert_webhook_url.strip()),
        }

    @app.post("/api/admin/boards/{slug}/test-webhook")
    async def test_board_webhook(
        request: Request,
        slug: str,
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        db: Database = request.state.rt.db
        http_client: httpx.AsyncClient = request.app.state.http_client
        board = await db.get_board_by_slug(slug)
        if board is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board nicht gefunden.")
        if not board.webhook_url:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Für dieses Board ist keine Webhook-URL hinterlegt.")
        try:
            target_url = validate_outbound_url(board.webhook_url, allow_private_lan=True, resolve_dns=True)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
        payload = {
            "title": f"3CX Wallboard Test-Alert: {board.name}",
            "text": f"Test-Benachrichtigung für Board '{board.name}' (/{board.slug}).",
            "board_slug": board.slug,
            "test": True,
        }
        try:
            resp = await http_client.post(target_url, json=payload, timeout=5.0)
            return {"ok": resp.is_success, "status_code": resp.status_code}
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Webhook-Test fehlgeschlagen (Ziel nicht erreichbar oder Zeitüberschreitung).",
            )

    @app.get("/api/admin/queues")
    async def admin_queues(
        request: Request, _user: str = Depends(require_admin)
    ) -> list[dict[str, str]]:
        collector: DataCollector = request.state.rt.collector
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
        db: Database = request.state.rt.db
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
        db: Database = request.state.rt.db
        engine: StateEngine = request.state.rt.engine
        collector: DataCollector = request.state.rt.collector
        broadcaster: SSEBroadcaster = request.state.rt.broadcaster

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
        db: Database = request.state.rt.db
        engine: StateEngine = request.state.rt.engine
        collector: DataCollector = request.state.rt.collector
        broadcaster: SSEBroadcaster = request.state.rt.broadcaster

        board = await db.update_board(slug, payload)
        if board is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Board '{slug}' nicht gefunden.",
            )

        broadcaster.invalidate_board(slug)
        if payload.regenerate_token:
            broadcaster.disconnect_board(slug)
        state = await engine.build_board_state(board, collector.data)
        await broadcaster.publish(state, force=True)
        return board

    @app.delete("/api/admin/boards/{slug}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_board(
        request: Request,
        slug: str,
        _user: str = Depends(require_admin),
    ) -> None:
        db: Database = request.state.rt.db
        broadcaster: SSEBroadcaster = request.state.rt.broadcaster
        deleted = await db.delete_board(slug)
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Board '{slug}' nicht gefunden.",
            )
        broadcaster.invalidate_board(slug)
        broadcaster.disconnect_board(slug)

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
        db: Database = request.state.rt.db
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
        db: Database = request.state.rt.db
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
        db: Database = request.state.rt.db
        client_ip = request.client.host if request.client else "unknown"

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
        db: Database = request.state.rt.db
        return await db.list_audit_logs(limit=100)

    @app.get("/api/admin/reports/schedules", response_model=list[ReportScheduleRecord])
    async def list_schedules(
        request: Request,
        _user: str = Depends(require_admin),
    ) -> list[ReportScheduleRecord]:
        db: Database = request.state.rt.db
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
        db: Database = request.state.rt.db
        return await db.create_report_schedule(payload)

    @app.delete("/api/admin/reports/schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_schedule(
        request: Request,
        schedule_id: int,
        _user: str = Depends(require_admin),
    ) -> None:
        db: Database = request.state.rt.db
        deleted = await db.delete_report_schedule(schedule_id)
        if not deleted:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Zeitplan nicht gefunden.")

    @app.post("/api/admin/reports/schedules/{schedule_id}/run")
    async def run_schedule_now(
        request: Request,
        schedule_id: int,
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        db: Database = request.state.rt.db
        scheduler: ReportScheduler = request.state.rt.report_scheduler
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
        collector: DataCollector = request.state.rt.collector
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
        collector: DataCollector = request.state.rt.collector
        db: Database = request.state.rt.db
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

        emergency_locations = [
            {
                "id": e.get("Id"),
                "name": str(e.get("Name") or e.get("Description") or "Standort"),
                "address": str(e.get("Address") or e.get("Street") or e.get("City") or "—"),
                "location": str(e.get("Location") or e.get("Subnet") or e.get("Group") or "—"),
            }
            for e in raw.emergency_locations
        ]

        return {
            "groups": sorted(groups, key=lambda x: x["name"].lower()),
            "holidays": holidays,
            "ring_groups": sorted(ring_groups, key=lambda x: x["number"]),
            "inbound_rules": sorted(inbound_rules, key=lambda x: (x["did"], x["name"])),
            "emergency_locations": emergency_locations,
            "sbc_count": len(raw.sbcs),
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
        collector: DataCollector = request.state.rt.collector
        token_manager: TokenManager = request.state.rt.token_manager

        if request.state.rt.settings.mock_mode:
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
                "queue_staffing": [
                    {"queue": "800", "sessions": 18, "unique_agents": 5, "total_hours": 34.5},
                    {"queue": "801", "sessions": 14, "unique_agents": 4, "total_hours": 26.0},
                ],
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
        login_path = (
            f"/xapi/v1/ReportAgentLoginHistory/Pbx.GetAgentLoginHistoryData("
            f"clientTimeZone='Europe/Berlin',startDt={p_from},endDt={p_to},"
            f"queueDnStr='{q_dns}',agentDnStr='')"
        )

        rg_rows, cb_rows, fcb_rows, sla_rows, login_rows = await asyncio.gather(
            _safe_get(rg_path) if rg_dns else asyncio.sleep(0, result=[]),
            _safe_get(cb_path) if q_dns else asyncio.sleep(0, result=[]),
            _safe_get(fcb_path) if q_dns else asyncio.sleep(0, result=[]),
            _safe_get(sla_path) if q_dns else asyncio.sleep(0, result=[]),
            _safe_get(login_path) if q_dns else asyncio.sleep(0, result=[]),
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

        # Aggregate ReportAgentLoginHistory anonymized per queue (no individual agent names)
        from app.engine import parse_duration_seconds

        staffing_by_q: dict[str, dict[str, Any]] = {}
        for row in login_rows:
            qn = str(row.get("QueueDn") or row.get("Queue") or row.get("QueueNumber") or "—").strip()
            ag = str(row.get("AgentDn") or row.get("Agent") or "").strip()
            dur_sec = parse_duration_seconds(
                row.get("LoggedInInterval") or row.get("Duration") or row.get("TotalTime")
            )
            entry = staffing_by_q.setdefault(qn, {"queue": qn, "sessions": 0, "agents": set(), "sec": 0})
            entry["sessions"] += 1
            if ag:
                entry["agents"].add(ag)
            entry["sec"] += dur_sec

        queue_staffing = sorted(
            [
                {
                    "queue": v["queue"],
                    "sessions": v["sessions"],
                    "unique_agents": len(v["agents"]),
                    "total_hours": round(v["sec"] / 3600.0, 1),
                }
                for v in staffing_by_q.values()
            ],
            key=lambda x: x["sessions"],
            reverse=True,
        )

        return {
            "date_from": d_from,
            "date_to": d_to,
            "ring_group_stats": rg_stats,
            "callbacks_count": len(cb_rows),
            "failed_callbacks_count": len(fcb_rows),
            "sla_breaches_count": len(sla_rows),
            "sla_breaches": sla_breaches,
            "queue_staffing": queue_staffing,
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
        collector: DataCollector = request.state.rt.collector
        token_manager: TokenManager = request.state.rt.token_manager
        needle = q.strip()

        if request.state.rt.settings.mock_mode or not needle:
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
        collector: DataCollector = request.state.rt.collector
        token_manager: TokenManager = request.state.rt.token_manager
        db: Database = request.state.rt.db

        if not request.state.rt.settings.mock_mode:
            try:
                await token_manager.request_json("DELETE", f"/xapi/v1/Blocklist({entry_id})", timeout=10.0)
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"IP-Entsperrung in 3CX fehlgeschlagen: {exc}")
            await collector.poll_slow_once(force_static=True)

        client_ip = request.client.host if request.client else "unknown"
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
        collector: DataCollector = request.state.rt.collector
        token_manager: TokenManager = request.state.rt.token_manager
        db: Database = request.state.rt.db

        caller_id = payload.caller_id.strip()
        desc = payload.description.strip()
        if not request.state.rt.settings.mock_mode:
            try:
                await token_manager.request_json(
                    "POST",
                    "/xapi/v1/BlackListNumbers",
                    json_body={"CallerId": caller_id, "Description": desc},
                    timeout=10.0,
                )
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"Rufnummernsperre in 3CX fehlgeschlagen: {exc}")
            await collector.poll_slow_once(force_static=True)

        client_ip = request.client.host if request.client else "unknown"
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
        collector: DataCollector = request.state.rt.collector
        token_manager: TokenManager = request.state.rt.token_manager
        db: Database = request.state.rt.db

        try:
            safe_id = sanitize_blacklist_number_id(number_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
        if not request.state.rt.settings.mock_mode:
            try:
                await token_manager.request_json(
                    "DELETE", f"/xapi/v1/BlackListNumbers('{safe_id}')", timeout=10.0
                )
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"Entfernen der Sperre fehlgeschlagen: {exc}")
            await collector.poll_slow_once(force_static=True)

        client_ip = request.client.host if request.client else "unknown"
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
        db: Database = request.state.rt.db
        collector: DataCollector = request.state.rt.collector
        http_client: httpx.AsyncClient = request.app.state.http_client

        norm = normalize_phone(payload.number)
        if not norm:
            raise HTTPException(status_code=400, detail="Ungültige Rufnummer.")

        already_blocked = any(
            normalize_phone(str(n.get("CallerId") or n.get("Id") or "")) == norm
            for n in collector.data.blacklist_numbers
        )

        if not payload.force_refresh:
            cached = await db.get_cached_spam_check(norm, max_age_days=request.state.rt.settings.spam_cache_days)
            if cached is not None:
                return {
                    **cached,
                    "number": norm,
                    "already_blocked_in_3cx": already_blocked,
                }

        try:
            result = await check_spam_reputation(
                http_client=http_client,
                settings=request.state.rt.settings,
                raw_number=norm,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except httpx.HTTPStatusError as exc:
            logger.warning("Spam provider returned HTTP %s", exc.response.status_code)
            raise HTTPException(
                status_code=502,
                detail=f"Spam-Check fehlgeschlagen (Upstream HTTP {exc.response.status_code}).",
            )
        except httpx.RequestError:
            logger.warning("Spam provider network error (details omitted to protect API key)")
            raise HTTPException(
                status_code=502,
                detail="Spam-Check fehlgeschlagen (Anbieter nicht erreichbar).",
            )
        except Exception:
            logger.warning("Unexpected spam-check error")
            raise HTTPException(status_code=502, detail="Spam-Check fehlgeschlagen.")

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
        request: Request,
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        ts = request.state.rt.settings
        countries = [
            {"code": c, "name": COUNTRY_NAMES.get(c, c)}
            for c in ts.holiday_country_list
        ]
        return {
            "default_country": ts.default_holiday_country.upper(),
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
        collector: DataCollector = request.state.rt.collector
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
        collector: DataCollector = request.state.rt.collector
        token_manager: TokenManager = request.state.rt.token_manager
        db: Database = request.state.rt.db
        cc = payload.country.strip().upper()
        rc = payload.state.strip().upper()

        result = await push_holidays_to_3cx(
            token_manager=token_manager,
            holidays=[h.model_dump() for h in payload.holidays],
            target_groups=payload.groups,
            existing_3cx=collector.data.holidays,
            holiday_prompt=payload.holiday_prompt,
            mock_mode=request.state.rt.settings.mock_mode,
        )

        client_ip = request.client.host if request.client else "unknown"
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

        if result["created"] > 0 and not request.state.rt.settings.mock_mode:
            await collector.poll_slow_once(force_static=True)

        return result

    @app.put("/api/admin/holidays/group-state")
    async def save_group_state(
        request: Request,
        payload: GroupStateUpdate,
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        db: Database = request.state.rt.db
        code = payload.state_code.strip().upper()
        await db.set_group_state(payload.group_number, code)
        return {"ok": True, "group_number": payload.group_number, "state_code": code}

    @app.delete("/api/admin/holidays/{holiday_id}")
    async def delete_3cx_holiday(
        request: Request,
        holiday_id: int,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        collector: DataCollector = request.state.rt.collector
        token_manager: TokenManager = request.state.rt.token_manager
        db: Database = request.state.rt.db

        target = next((h for h in collector.data.holidays if h.get("Id") == holiday_id), None)
        hol_label = f"{target.get('Name', '')} ({target.get('Group', '')})" if target else f"ID {holiday_id}"

        if not request.state.rt.settings.mock_mode:
            try:
                await token_manager.request_json("DELETE", f"/xapi/v1/Holidays({holiday_id})", timeout=10.0)
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Löschen in 3CX fehlgeschlagen: {exc}",
                )
            await collector.poll_slow_once(force_static=True)

        client_ip = request.client.host if request.client else "unknown"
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
        collector: DataCollector = request.state.rt.collector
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
        collector: DataCollector = request.state.rt.collector
        token_manager: TokenManager = request.state.rt.token_manager
        db: Database = request.state.rt.db

        user = next(
            (u for u in collector.data.users if str(u.get("Number") or "").strip() == payload.extension),
            None,
        )
        if user is None:
            raise HTTPException(status_code=404, detail=f"Nebenstelle {payload.extension} nicht gefunden.")

        new_status = "LoggedIn" if payload.logged_in else "LoggedOut"
        if not request.state.rt.settings.mock_mode:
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

        client_ip = request.client.host if request.client else "unknown"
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
        collector: DataCollector = request.state.rt.collector
        token_manager: TokenManager = request.state.rt.token_manager
        db: Database = request.state.rt.db

        grp = next(
            (g for g in collector.data.groups if str(g.get("Number") or "").strip() == payload.group_number),
            None,
        )
        if grp is None:
            raise HTTPException(status_code=404, detail=f"Abteilung {payload.group_number} nicht gefunden.")

        if not request.state.rt.settings.mock_mode:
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
            await collector.poll_slow_once(force_static=True)

        client_ip = request.client.host if request.client else "unknown"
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
        request: Request, _user: str = Depends(require_tenant_admin)
    ) -> dict[str, Any]:
        """Return editable settings for the active tenant — NEVER exposes plaintext secrets."""
        ts = request.state.rt.settings
        ctx: AuthContext = request.state.auth
        return {
            "threecx_url": ts.threecx_url,
            "threecx_client_id": ts.threecx_client_id,
            "has_threecx_api_key": bool(ts.threecx_api_key),
            "mock_mode": ts.mock_mode,
            "verify_ssl": ts.verify_ssl,
            "has_system_alert_webhook": bool(ts.system_alert_webhook_url),
            "system_alert_cooldown_sec": ts.system_alert_cooldown_sec,
            "backup_max_age_hours": ts.backup_max_age_hours,
            "spam_provider": ts.spam_provider,
            "has_spam_api_key": bool(ts.spam_api_key),
            "spam_partner_id": ts.spam_partner_id,
            "spam_default_country": ts.spam_default_country,
            "spam_cache_days": ts.spam_cache_days,
            "holiday_countries": ts.holiday_countries,
            "default_holiday_country": ts.default_holiday_country,
            "ui_language": ts.ui_language or "de",
            "fast_poll_interval_sec": int(round(ts.fast_poll_interval_sec)),
            "slow_poll_interval_sec": int(round(ts.slow_poll_interval_sec)),
            "static_poll_interval_sec": int(ts.static_poll_interval_sec),
            "contacts_sync_interval_min": int(ts.contacts_sync_interval_min),
            "admin_user": ctx.user["username"],
            "has_custom_admin_pass": True,
        }

    @app.put("/api/admin/settings")
    async def update_admin_settings(
        request: Request,
        payload: AppSettingsUpdate,
        admin_user: str = Depends(require_tenant_admin),
    ) -> dict[str, Any]:
        rt: TenantRuntime = request.state.rt
        ctx: AuthContext = request.state.auth
        ts = rt.settings
        db: Database = rt.db
        auth_db: AuthDatabase = request.app.state.auth_db
        vault: SecretVault = request.app.state.vault
        token_manager: TokenManager = rt.token_manager
        collector: DataCollector = rt.collector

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
            "ui_language",
            "fast_poll_interval_sec",
            "slow_poll_interval_sec",
            "static_poll_interval_sec",
            "contacts_sync_interval_min",
        ]
        old_threecx_url = ts.threecx_url.strip().rstrip("/")
        old_verify_ssl = ts.verify_ssl
        new_threecx_url = (
            payload.threecx_url.strip().rstrip("/") if payload.threecx_url is not None else old_threecx_url
        )
        if payload.threecx_url is not None and new_threecx_url:
            try:
                validate_outbound_url(new_threecx_url, allow_private_lan=True, resolve_dns=False)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            if (
                new_threecx_url != old_threecx_url
                and ts.threecx_api_key.strip()
                and not (payload.threecx_api_key and payload.threecx_api_key.strip())
            ):
                raise HTTPException(
                    status_code=400,
                    detail="Bei Änderung der 3CX-URL muss der 3CX API-Schlüssel aus Sicherheitsgründen erneut eingegeben werden.",
                )

        for field_name in plain_fields:
            val = getattr(payload, field_name)
            if val is None:
                continue
            if field_name == "threecx_url":
                val = str(val).strip().rstrip("/")
            elif isinstance(val, str):
                val = val.strip()
            setattr(ts, field_name, val)
            to_store.append((field_name, str(val).lower() if isinstance(val, bool) else str(val), False))
            changed_keys.append(field_name)
            if field_name in {"threecx_url", "threecx_client_id", "mock_mode", "verify_ssl"}:
                threecx_changed = True

        # Encrypted secret fields (only overwrite when non-empty)
        if payload.threecx_api_key and payload.threecx_api_key.strip():
            sec = payload.threecx_api_key.strip()
            ts.threecx_api_key = sec
            to_store.append(("threecx_api_key", vault.encrypt(sec), True))
            changed_keys.append("threecx_api_key(encrypted)")
            threecx_changed = True

        if payload.spam_api_key and payload.spam_api_key.strip():
            sec = payload.spam_api_key.strip()
            ts.spam_api_key = sec
            to_store.append(("spam_api_key", vault.encrypt(sec), True))
            changed_keys.append("spam_api_key(encrypted)")

        if payload.clear_system_alert_webhook:
            ts.system_alert_webhook_url = ""
            to_store.append(("system_alert_webhook_url", "", True))
            changed_keys.append("system_alert_webhook_url(cleared)")
        elif payload.system_alert_webhook_url and payload.system_alert_webhook_url.strip():
            wh = payload.system_alert_webhook_url.strip()
            try:
                wh = validate_outbound_url(wh, allow_private_lan=True, resolve_dns=False)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            ts.system_alert_webhook_url = wh
            to_store.append(("system_alert_webhook_url", vault.encrypt(wh), True))
            changed_keys.append("system_alert_webhook_url(encrypted)")

        # PBKDF2-hashed password update for currently logged-in user in central auth.db
        if payload.admin_pass and payload.admin_pass.strip():
            pw_hash = hash_password(payload.admin_pass.strip())
            await auth_db.update_user(ctx.user["id"], password_hash=pw_hash)
            await auth_db.delete_user_sessions(ctx.user["id"])
            changed_keys.append("admin_pass(pbkdf2)")

        if to_store:
            await db.set_app_settings(to_store)

        if ts.verify_ssl != old_verify_ssl:
            await rt.rebuild_pbx_client()

        if threecx_changed:
            await token_manager.invalidate_token()
            collector.clear_backoff()
            collector._data.mock_mode = ts.mock_mode
            if ts.mock_mode and collector._mock is None:
                from app.collector import MockDataGenerator
                collector._mock = MockDataGenerator()
            await collector.poll_fast_once(force_users=True)

        client_ip = request.client.host if request.client else "unknown"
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
        _user: str = Depends(require_tenant_admin),
    ) -> dict[str, Any]:
        ts = request.state.rt.settings
        saved_url = ts.threecx_url.strip().rstrip("/")
        url = (payload.threecx_url or saved_url).strip().rstrip("/")
        client_id = (payload.threecx_client_id or ts.threecx_client_id).strip()
        supplied_key = (payload.threecx_api_key or "").strip()
        verify = ts.verify_ssl if payload.verify_ssl is None else payload.verify_ssl

        try:
            url = validate_outbound_url(url, allow_private_lan=True, resolve_dns=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        # Never send the stored secret to a different URL than the saved 3CX server
        if url != saved_url and not supplied_key:
            raise HTTPException(
                status_code=400,
                detail="Für eine geänderte 3CX-URL muss der API-Schlüssel aus Sicherheitsgründen explizit angegeben werden.",
            )
        api_key = supplied_key or ts.threecx_api_key.strip()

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
        except httpx.HTTPStatusError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"3CX-Verbindungstest fehlgeschlagen (HTTP {exc.response.status_code}).",
            )
        except Exception:
            raise HTTPException(
                status_code=502,
                detail="3CX-Verbindungstest fehlgeschlagen (Server nicht erreichbar oder ungültige Antwort).",
            )

    @app.post("/api/admin/settings/test-health-webhook")
    async def test_health_webhook(
        request: Request,
        _user: str = Depends(require_tenant_admin),
    ) -> dict[str, Any]:
        ts = request.state.rt.settings
        wh = ts.system_alert_webhook_url.strip()
        if not wh:
            raise HTTPException(status_code=400, detail="Kein IT-Health-Webhook gespeichert.")
        try:
            wh = validate_outbound_url(wh, allow_private_lan=True, resolve_dns=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        http_client: httpx.AsyncClient = request.app.state.http_client
        payload = {
            "title": "SwitchBoard IT-Health Test-Alert",
            "text": "Verbindungstest des 24/7 IT-Health-Webhooks erfolgreich.",
            "test": True,
        }
        try:
            resp = await http_client.post(wh, json=payload, timeout=5.0)
            return {"ok": resp.is_success, "status_code": resp.status_code}
        except Exception:
            raise HTTPException(
                status_code=502,
                detail="Webhook-Test fehlgeschlagen (Ziel nicht erreichbar oder Zeitüberschreitung).",
            )

    # ------------------------------------------------------------------
    # Company Phonebook Editor (3CX Contacts CRUD & CSV Import/Export)
    # ------------------------------------------------------------------

    def _norm_contact(c: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": c.get("Id"),
            "first_name": str(c.get("FirstName") or ""),
            "last_name": str(c.get("LastName") or ""),
            "company_name": str(c.get("CompanyName") or ""),
            "business": str(c.get("Business") or ""),
            "business2": str(c.get("Business2") or ""),
            "phone_number": str(c.get("PhoneNumber") or ""),
            "mobile2": str(c.get("Mobile2") or ""),
            "home": str(c.get("Home") or ""),
            "business_fax": str(c.get("BusinessFax") or ""),
            "other": str(c.get("Other") or ""),
            "email": str(c.get("Email") or ""),
            "title": str(c.get("Title") or ""),
            "department": str(c.get("Department") or ""),
            "tag": str(c.get("Tag") or ""),
        }

    def _payload_to_3cx_contact(payload: ContactPayload) -> dict[str, str]:
        return {
            "FirstName": payload.first_name.strip(),
            "LastName": payload.last_name.strip(),
            "CompanyName": payload.company_name.strip(),
            "Business": payload.business.strip(),
            "Business2": payload.business2.strip(),
            "PhoneNumber": payload.phone_number.strip(),
            "Mobile2": payload.mobile2.strip(),
            "Home": payload.home.strip(),
            "BusinessFax": payload.business_fax.strip(),
            "Other": payload.other.strip(),
            "Email": payload.email.strip(),
            "Title": payload.title.strip(),
            "Department": payload.department.strip(),
            "Tag": payload.tag.strip(),
        }

    def _build_contacts_filter(q: str, letter: str) -> str | None:
        clauses: list[str] = []
        needle = q.strip()
        if needle:
            s = needle.replace("'", "''")
            clauses.append(
                f"(contains(FirstName,'{s}') or contains(LastName,'{s}') "
                f"or contains(CompanyName,'{s}') or contains(Business,'{s}') "
                f"or contains(PhoneNumber,'{s}') or contains(Email,'{s}') or contains(Tag,'{s}'))"
            )
        ltr = letter.strip().upper()
        if len(ltr) == 1 and ltr.isalpha():
            clauses.append(
                f"(startswith(LastName,'{ltr}') or startswith(CompanyName,'{ltr}') or startswith(FirstName,'{ltr}'))"
            )
        return " and ".join(clauses) if clauses else None

    @app.get("/api/admin/contacts")
    async def list_contacts(
        request: Request,
        q: str = Query(default="", max_length=100),
        letter: str = Query(default="", max_length=1),
        sort: str = Query(default="lastname", pattern=r"^(lastname|company|newest)$"),
        skip: int = Query(default=0, ge=0),
        top: int = Query(default=50, ge=1, le=100),
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        rt: TenantRuntime = request.state.rt
        meta = await rt.db.get_contacts_cache_meta()
        # First-time lazy sync if cache has never been populated yet
        if meta["count"] == 0 and not meta["last_synced_at"]:
            try:
                await rt.sync_contacts_from_3cx(force=True)
                meta = await rt.db.get_contacts_cache_meta()
            except Exception as exc:
                if not rt.settings.mock_mode:
                    raise HTTPException(status_code=502, detail=f"3CX Kontakte konnten nicht geladen werden: {exc}")

        total, items = await rt.db.query_contacts_cache(
            q=q, letter=letter, sort=sort, skip=skip, top=top
        )
        return {
            "total": total,
            "skip": skip,
            "top": top,
            "items": items,
            "cached": True,
            "cached_total": meta["count"],
            "last_synced_at": meta["last_synced_at"],
            "sync_interval_min": int(rt.settings.contacts_sync_interval_min),
        }

    @app.post("/api/admin/contacts/sync")
    async def sync_contacts_now(
        request: Request,
        _user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        """Force an immediate 3CX -> SQLite phonebook cache refresh."""
        rt: TenantRuntime = request.state.rt
        try:
            res = await rt.sync_contacts_from_3cx(force=True)
            return {"ok": True, **res}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"3CX Telefonbuch-Sync fehlgeschlagen: {exc}")

    @app.get("/api/admin/contacts/export.csv")
    async def export_contacts_3cx_csv(
        request: Request,
        q: str = Query(default="", max_length=100),
        letter: str = Query(default="", max_length=1),
        _user: str = Depends(require_admin),
    ) -> Response:
        """Export cached contacts in the official 3CX V20 CSV format (0 extra 3CX API calls)."""
        rt: TenantRuntime = request.state.rt
        meta = await rt.db.get_contacts_cache_meta()
        if meta["count"] == 0 and not meta["last_synced_at"]:
            try:
                await rt.sync_contacts_from_3cx(force=True)
            except Exception as exc:
                if not rt.settings.mock_mode:
                    raise HTTPException(status_code=502, detail=f"3CX Kontakte-Export fehlgeschlagen: {exc}")

        _, rows = await rt.db.query_contacts_cache(
            q=q, letter=letter, sort="lastname", skip=0, top=15000
        )

        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=",", lineterminator="\r\n")
        writer.writerow([
            "FirstName", "LastName", "Company", "Mobile", "Mobile2", "Home",
            "Business", "Business2", "Email", "Other", "BusinessFax", "Pager", "Tag",
        ])
        for c in rows:
            writer.writerow([
                sanitize_csv_cell(c.get("first_name") or ""),
                sanitize_csv_cell(c.get("last_name") or ""),
                sanitize_csv_cell(c.get("company_name") or ""),
                sanitize_csv_cell(c.get("phone_number") or ""),
                sanitize_csv_cell(c.get("mobile2") or ""),
                sanitize_csv_cell(c.get("home") or ""),
                sanitize_csv_cell(c.get("business") or ""),
                sanitize_csv_cell(c.get("business2") or ""),
                sanitize_csv_cell(c.get("email") or ""),
                sanitize_csv_cell(c.get("other") or ""),
                sanitize_csv_cell(c.get("business_fax") or ""),
                "",
                sanitize_csv_cell(c.get("tag") or ""),
            ])
        csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return Response(
            content=csv_bytes,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="3cx-contacts-export.csv"'},
        )

    @app.post("/api/admin/contacts", status_code=status.HTTP_201_CREATED)
    async def create_contact(
        request: Request,
        payload: ContactPayload,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        rt: TenantRuntime = request.state.rt
        token_manager: TokenManager = rt.token_manager
        db: Database = rt.db
        body = _payload_to_3cx_contact(payload)
        if rt.settings.mock_mode:
            new_id = max((int(c.get("Id") or 0) for c in rt.mock_contacts_store), default=0) + 1
            rec = {"Id": new_id, **body}
            rt.mock_contacts_store.insert(0, rec)
            result = _norm_contact(rec)
            await db.upsert_contact_cache(result)
        else:
            try:
                res = await token_manager.request_json("POST", "/xapi/v1/Contacts", json_body=body, timeout=10.0)
                result = _norm_contact(res) if isinstance(res, dict) and res else {"id": None, **payload.model_dump()}
                if result.get("id") is not None:
                    await db.upsert_contact_cache(result)
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"Kontakt anlegen fehlgeschlagen: {exc}")

        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await db.add_audit_log(
            admin_user=admin_user,
            action="create_3cx_contact",
            reason=f"Kontakt angelegt: {body['FirstName']} {body['LastName']} ({body['CompanyName']})".strip(),
            date_from=today_str,
            date_to=today_str,
            queue_filter="contacts",
            client_ip=request.client.host if request.client else "unknown",
        )
        return result

    @app.patch("/api/admin/contacts/{contact_id}")
    async def update_contact(
        request: Request,
        contact_id: int,
        payload: ContactPayload,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        rt: TenantRuntime = request.state.rt
        token_manager: TokenManager = rt.token_manager
        db: Database = rt.db
        body = _payload_to_3cx_contact(payload)
        if rt.settings.mock_mode:
            for c in rt.mock_contacts_store:
                if int(c.get("Id") or 0) == contact_id:
                    c.update(body)
                    break
        else:
            try:
                await token_manager.request_json("PATCH", f"/xapi/v1/Contacts({contact_id})", json_body=body, timeout=10.0)
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"Kontakt aktualisieren fehlgeschlagen: {exc}")

        await db.upsert_contact_cache({"id": contact_id, **payload.model_dump()})
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await db.add_audit_log(
            admin_user=admin_user,
            action="update_3cx_contact",
            reason=f"Kontakt #{contact_id} bearbeitet: {body['FirstName']} {body['LastName']} ({body['CompanyName']})".strip(),
            date_from=today_str,
            date_to=today_str,
            queue_filter="contacts",
            client_ip=request.client.host if request.client else "unknown",
        )
        return {"ok": True, "id": contact_id}

    @app.delete("/api/admin/contacts/{contact_id}")
    async def delete_contact(
        request: Request,
        contact_id: int,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        rt: TenantRuntime = request.state.rt
        token_manager: TokenManager = rt.token_manager
        db: Database = rt.db
        if rt.settings.mock_mode:
            rt.mock_contacts_store[:] = [c for c in rt.mock_contacts_store if int(c.get("Id") or 0) != contact_id]
        else:
            try:
                await token_manager.request_json("DELETE", f"/xapi/v1/Contacts({contact_id})", timeout=10.0)
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"Kontakt löschen fehlgeschlagen: {exc}")

        await db.delete_contact_cache(contact_id)
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await db.add_audit_log(
            admin_user=admin_user,
            action="delete_3cx_contact",
            reason=f"Kontakt #{contact_id} aus 3CX-Telefonbuch gelöscht",
            date_from=today_str,
            date_to=today_str,
            queue_filter="contacts",
            client_ip=request.client.host if request.client else "unknown",
        )
        return {"ok": True, "deleted_id": contact_id}

    @app.post("/api/admin/contacts/import-csv")
    async def import_contacts_csv(
        request: Request,
        payload: ContactCsvImportRequest,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        """Import contacts from official 3CX CSV or German CSV with local-cache duplicate check + write-through."""
        rt: TenantRuntime = request.state.rt
        token_manager: TokenManager = rt.token_manager
        db: Database = rt.db
        text = payload.csv_text.lstrip("\ufeff").strip()
        first_line = text.splitlines()[0] if text else ""
        delimiter = ";" if first_line.count(";") >= first_line.count(",") else ","
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)

        created = 0
        skipped = 0
        errors: list[str] = []
        for idx, row in enumerate(reader, start=2):
            norm_row = {str(k).strip().lower(): str(v or "").strip() for k, v in row.items() if k}
            body = {
                "FirstName": norm_row.get("firstname") or norm_row.get("vorname") or norm_row.get("first_name") or "",
                "LastName": norm_row.get("lastname") or norm_row.get("nachname") or norm_row.get("last_name") or "",
                "CompanyName": norm_row.get("company") or norm_row.get("companyname") or norm_row.get("firma") or "",
                "Business": norm_row.get("business") or norm_row.get("telefon") or norm_row.get("phone") or "",
                "Business2": norm_row.get("business2") or "",
                "PhoneNumber": norm_row.get("mobile") or norm_row.get("phonenumber") or norm_row.get("mobil") or "",
                "Mobile2": norm_row.get("mobile2") or "",
                "Home": norm_row.get("home") or norm_row.get("privat") or "",
                "BusinessFax": norm_row.get("businessfax") or norm_row.get("fax") or "",
                "Other": norm_row.get("other") or "",
                "Email": norm_row.get("email") or norm_row.get("e-mail") or "",
                "Title": norm_row.get("title") or norm_row.get("titel") or "",
                "Department": norm_row.get("department") or norm_row.get("abteilung") or "",
                "Tag": norm_row.get("tag") or "",
            }
            if not any([body["FirstName"], body["LastName"], body["CompanyName"]]):
                continue

            # Fast duplicate check against local SQLite contacts_cache (0 extra 3CX GETs!)
            if payload.skip_duplicates and (body["Business"] or body["PhoneNumber"]):
                if await db.contact_exists_in_cache(body["Business"], body["PhoneNumber"]):
                    skipped += 1
                    continue

            if rt.settings.mock_mode:
                new_id = max((int(c.get("Id") or 0) for c in rt.mock_contacts_store), default=0) + 1
                rec = {"Id": new_id, **body}
                rt.mock_contacts_store.insert(0, rec)
                await db.upsert_contact_cache(_norm_contact(rec))
                created += 1
            else:
                try:
                    res = await token_manager.request_json("POST", "/xapi/v1/Contacts", json_body=body, timeout=10.0)
                    if isinstance(res, dict) and res.get("Id") is not None:
                        await db.upsert_contact_cache(_norm_contact(res))
                    created += 1
                except Exception as exc:
                    errors.append(f"Zeile {idx}: {exc}")
            if created + skipped + len(errors) >= 200:
                break

        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await db.add_audit_log(
            admin_user=admin_user,
            action="import_3cx_contacts_csv",
            reason=f"CSV-Kontaktimport: {created} angelegt, {skipped} Duplikate übersprungen, {len(errors)} Fehler",
            date_from=today_str,
            date_to=today_str,
            queue_filter="contacts",
            client_ip=request.client.host if request.client else "unknown",
        )
        return {"created": created, "skipped": skipped, "errors": errors[:10]}

    # ------------------------------------------------------------------
    # Vacation & Absence Planner (All 3CX Users Presence Control)
    # ------------------------------------------------------------------

    @app.get("/api/admin/team-control/users")
    async def list_all_users_presence(
        request: Request, _user: str = Depends(require_admin)
    ) -> list[dict[str, Any]]:
        collector: DataCollector = request.state.rt.collector
        users = [
            {
                "id": u.get("Id"),
                "extension": str(u.get("Number") or "").strip(),
                "name": str(u.get("DisplayName") or f"{u.get('FirstName','')} {u.get('LastName','')}".strip() or u.get("Number") or ""),
                "profile": str(u.get("CurrentProfileName") or "Available"),
                "queue_status": str(u.get("QueueStatus") or "—"),
                "registered": bool(u.get("IsRegistered", False)),
            }
            for u in collector.data.users
            if u.get("Number")
        ]
        return sorted(users, key=lambda x: x["name"].lower())

    @app.post("/api/admin/team-control/user-profile")
    async def update_user_profile(
        request: Request,
        payload: UserProfileUpdateRequest,
        admin_user: str = Depends(require_admin),
    ) -> dict[str, Any]:
        collector: DataCollector = request.state.rt.collector
        token_manager: TokenManager = request.state.rt.token_manager
        db: Database = request.state.rt.db

        user = next(
            (u for u in collector.data.users if str(u.get("Number") or "").strip() == payload.extension),
            None,
        )
        if user is None:
            raise HTTPException(status_code=404, detail=f"Mitarbeiter #{payload.extension} nicht gefunden.")

        if not request.state.rt.settings.mock_mode:
            user_id = user.get("Id")
            if user_id is None:
                raise HTTPException(status_code=400, detail="Benutzer-ID nicht verfügbar.")
            try:
                await token_manager.request_json(
                    "PATCH",
                    f"/xapi/v1/Users({user_id})",
                    json_body={"CurrentProfileName": payload.profile},
                    timeout=10.0,
                )
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"Präsenzprofil-Änderung fehlgeschlagen: {exc}")
            await collector.poll_fast_once()
        else:
            user["CurrentProfileName"] = payload.profile

        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        await db.add_audit_log(
            admin_user=admin_user,
            action="update_user_profile",
            reason=f"Präsenzprofil {user.get('DisplayName', payload.extension)} (#{payload.extension}) -> {payload.profile}",
            date_from=today_str,
            date_to=today_str,
            queue_filter=payload.extension,
            client_ip=request.client.host if request.client else "unknown",
        )
        return {"ok": True, "extension": payload.extension, "profile": payload.profile}

    return app


app = create_app()
