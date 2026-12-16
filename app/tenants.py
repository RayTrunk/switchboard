"""Multi-tenant runtime manager: isolated DB, Collector, TokenManager, SSE per tenant."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.auth import TokenManager
from app.auth_db import AuthDatabase
from app.broadcaster import SSEBroadcaster
from app.collector import DataCollector, RawPbxData
from app.config import Settings
from app.crypto import SecretVault
from app.database import Database
from app.engine import StateEngine
from app.reports import ReportScheduler, seed_mock_call_events_if_empty

logger = logging.getLogger(__name__)


def _default_mock_contacts() -> list[dict[str, Any]]:
    return [
        {
            "Id": 1,
            "FirstName": "Max",
            "LastName": "Mustermann",
            "CompanyName": "Beispiel GmbH",
            "Business": "+4930123456",
            "PhoneNumber": "+49170112233",
            "Email": "max@beispiel.de",
            "Department": "Vertrieb",
            "Tag": "Kunde",
        },
        {
            "Id": 2,
            "FirstName": "Erika",
            "LastName": "Musterfrau",
            "CompanyName": "Nord Logistik",
            "Business": "+4940987654",
            "PhoneNumber": "",
            "Email": "info@nord-logistik.de",
            "Department": "Einkauf",
            "Tag": "Lieferant",
        },
    ]


class TenantRuntime:
    """Self-contained runtime stack for a single SwitchBoard tenant."""

    def __init__(
        self,
        *,
        tenant: dict[str, Any],
        settings: Settings,
        db: Database,
        pbx_http_client: httpx.AsyncClient,
        ext_http_client: httpx.AsyncClient,
    ) -> None:
        self.tenant = tenant
        self.settings = settings
        self.db = db
        self.pbx_http_client = pbx_http_client
        self.ext_http_client = ext_http_client
        self.token_manager = TokenManager(settings, pbx_http_client)
        self.engine = StateEngine(db, ext_http_client)
        self.broadcaster = SSEBroadcaster(heartbeat_interval_sec=settings.heartbeat_interval_sec)
        self.mock_contacts_store: list[dict[str, Any]] = _default_mock_contacts()
        self.last_admin_activity: float = time.monotonic()
        self._contacts_sync_lock = asyncio.Lock()
        self._contacts_sync_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

        async def handle_collector_update(raw: RawPbxData) -> None:
            boards = await self.db.list_boards()
            for board in boards:
                state = await self.engine.build_board_state(board, raw)
                await self.broadcaster.publish(state)

        async def handle_call_event(ev: dict[str, Any]) -> None:
            await self.db.insert_call_event(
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

        self.collector = DataCollector(
            settings=settings,
            token_manager=self.token_manager,
            on_update=handle_collector_update,
            on_call_event=handle_call_event,
            is_active_fn=self.is_active,
        )
        self.report_scheduler = ReportScheduler(db, ext_http_client)

    def touch_admin_activity(self) -> None:
        self.last_admin_activity = time.monotonic()

    def is_active(self) -> bool:
        return self.broadcaster.subscriber_count() > 0 or (time.monotonic() - self.last_admin_activity) < 120.0

    async def sync_contacts_from_3cx(self, force: bool = False) -> dict[str, Any]:
        """Pull all 3CX contacts into local SQLite contacts_cache (or seed mock contacts)."""
        async with self._contacts_sync_lock:
            if self.settings.mock_mode:
                meta = await self.db.get_contacts_cache_meta()
                if force or meta["count"] == 0:
                    cnt = await self.db.replace_contacts_cache(self.mock_contacts_store)
                    meta = await self.db.get_contacts_cache_meta()
                    return {"synced": cnt, "last_synced_at": meta["last_synced_at"], "mock": True}
                return {"synced": meta["count"], "last_synced_at": meta["last_synced_at"], "mock": True}

            if not force:
                meta = await self.db.get_contacts_cache_meta()
                interval_min = int(self.settings.contacts_sync_interval_min)
                if meta["last_synced_at"] and interval_min > 0:
                    try:
                        last_dt = datetime.fromisoformat(meta["last_synced_at"].replace("Z", "+00:00"))
                        age_sec = (datetime.now(timezone.utc) - last_dt).total_seconds()
                        if age_sec < interval_min * 60:
                            return {"synced": meta["count"], "last_synced_at": meta["last_synced_at"], "skipped": True}
                    except ValueError:
                        pass

            all_rows: list[dict[str, Any]] = []
            for page in range(150):  # up to 15,000 contacts in 100-row OData pages
                res = await self.token_manager.request_json(
                    "GET",
                    "/xapi/v1/Contacts",
                    params={"$top": 100, "$skip": page * 100, "$orderby": "Id asc"},
                    timeout=20.0,
                )
                batch = res.get("value", []) if isinstance(res, dict) else (res if isinstance(res, list) else [])
                all_rows.extend(batch)
                if len(batch) < 100:
                    break
            cnt = await self.db.replace_contacts_cache(all_rows)
            meta = await self.db.get_contacts_cache_meta()
            logger.info("Synced %d 3CX contacts into local SQLite cache for tenant '%s'", cnt, self.tenant["slug"])
            return {"synced": cnt, "last_synced_at": meta["last_synced_at"], "skipped": False}

    async def _contacts_sync_loop(self) -> None:
        # Slight initial delay so startup stays instant
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=15.0)
            return
        except asyncio.TimeoutError:
            pass
        while not self._stop_event.is_set():
            interval_min = int(self.settings.contacts_sync_interval_min)
            if interval_min > 0:
                try:
                    await self.sync_contacts_from_3cx(force=False)
                except Exception as exc:
                    logger.warning("Scheduled contacts cache sync failed for '%s': %s", self.tenant["slug"], exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=60.0)
                break
            except asyncio.TimeoutError:
                continue

    async def start(self) -> None:
        self._stop_event.clear()
        if self.settings.mock_mode:
            await seed_mock_call_events_if_empty(self.db)
            meta = await self.db.get_contacts_cache_meta()
            if meta["count"] == 0:
                await self.db.replace_contacts_cache(self.mock_contacts_store)
        await self.db.prune_old_call_events(retention_days=365)
        await self.collector.start()
        await self.report_scheduler.start()
        self._contacts_sync_task = asyncio.create_task(
            self._contacts_sync_loop(), name=f"contacts-sync-{self.tenant['slug']}"
        )

    async def stop(self) -> None:
        self._stop_event.set()
        if self._contacts_sync_task is not None:
            self._contacts_sync_task.cancel()
            await asyncio.gather(self._contacts_sync_task, return_exceptions=True)
            self._contacts_sync_task = None
        for board in await self.db.list_boards():
            self.broadcaster.disconnect_board(board.slug)
        await self.report_scheduler.stop()
        await self.collector.stop()
        await self.db.close()
        await self.pbx_http_client.aclose()

    async def rebuild_pbx_client(self) -> None:
        old_client = self.pbx_http_client
        new_client = httpx.AsyncClient(verify=self.settings.verify_ssl)
        self.pbx_http_client = new_client
        self.token_manager._http = new_client
        try:
            await old_client.aclose()
        except Exception:
            pass


class TenantManager:
    """Manages lifecycle and lookup of all active TenantRuntime instances."""

    def __init__(
        self,
        *,
        base_settings: Settings,
        auth_db: AuthDatabase,
        vault: SecretVault,
        ext_http_client: httpx.AsyncClient,
    ) -> None:
        self.base_settings = base_settings
        self.auth_db = auth_db
        self.vault = vault
        self.ext_http_client = ext_http_client
        self._runtimes_by_id: dict[int, TenantRuntime] = {}
        self._runtimes_by_slug: dict[str, TenantRuntime] = {}
        self.tenants_dir = Path(base_settings.database_path).parent / "tenants"

    def _build_tenant_settings(self, tenant: dict[str, Any]) -> Settings:
        if tenant["slug"] == "default":
            ts = self.base_settings.model_copy(deep=True)
            ts.database_path = tenant["db_path"]
            return ts
        # Non-default tenants start completely isolated from .env default PBX secrets
        return self.base_settings.model_copy(
            deep=True,
            update={
                "database_path": tenant["db_path"],
                "threecx_url": "",
                "threecx_client_id": "",
                "threecx_api_key": "",
                "mock_mode": True,
                "spam_provider": "",
                "spam_api_key": "",
                "spam_partner_id": "",
                "system_alert_webhook_url": "",
            },
        )

    async def _overlay_tenant_db_settings(
        self, db: Database, ts: Settings
    ) -> str:
        """Apply persisted (and encrypted) app_settings from tenant DB onto ts. Returns legacy admin_pass_hash if any."""
        legacy_pass_hash = ""
        stored = await db.get_all_app_settings()
        for k, (raw_val, is_secret) in stored.items():
            val = self.vault.decrypt(raw_val) if is_secret else raw_val
            if k == "admin_pass_hash":
                legacy_pass_hash = raw_val
            elif k in {"mock_mode", "verify_ssl"}:
                setattr(ts, k, val.lower() == "true")
            elif k in {
                "system_alert_cooldown_sec",
                "backup_max_age_hours",
                "spam_cache_days",
                "static_poll_interval_sec",
                "contacts_sync_interval_min",
            }:
                try:
                    setattr(ts, k, int(val))
                except ValueError:
                    pass
            elif k in {"fast_poll_interval_sec", "slow_poll_interval_sec"}:
                try:
                    setattr(ts, k, float(val))
                except ValueError:
                    pass
            elif hasattr(ts, k):
                setattr(ts, k, val.rstrip("/") if k == "threecx_url" else val)
        return legacy_pass_hash

    async def start_tenant(self, tenant: dict[str, Any]) -> TenantRuntime:
        tid = int(tenant["id"])
        if tid in self._runtimes_by_id:
            self._runtimes_by_id[tid].tenant = tenant
            return self._runtimes_by_id[tid]

        db = Database(tenant["db_path"])
        await db.connect()
        ts = self._build_tenant_settings(tenant)
        await self._overlay_tenant_db_settings(db, ts)

        pbx_client = httpx.AsyncClient(verify=ts.verify_ssl)
        rt = TenantRuntime(
            tenant=tenant,
            settings=ts,
            db=db,
            pbx_http_client=pbx_client,
            ext_http_client=self.ext_http_client,
        )
        await rt.start()
        self._runtimes_by_id[tid] = rt
        self._runtimes_by_slug[tenant["slug"]] = rt
        logger.info(
            "Started tenant '%s' (id=%d, mock=%s, db=%s)",
            tenant["slug"],
            tid,
            ts.mock_mode,
            tenant["db_path"],
        )
        return rt

    async def stop_tenant(self, tenant_id: int) -> None:
        rt = self._runtimes_by_id.pop(tenant_id, None)
        if rt is not None:
            self._runtimes_by_slug.pop(rt.tenant["slug"], None)
            await rt.stop()
            logger.info("Stopped tenant '%s' (id=%d)", rt.tenant["slug"], tenant_id)

    async def start_all(self) -> None:
        """Bootstrap default tenant/superadmin (preserving legacy admin_pass_hash) and start all active tenants."""
        # Peek at existing wallboard.db to carry over any PBKDF2 admin_pass_hash into auth.db
        legacy_hash = ""
        legacy_db_path = Path(self.base_settings.database_path)
        if legacy_db_path.exists():
            tmp_db = Database(legacy_db_path)
            await tmp_db.connect()
            try:
                stored = await tmp_db.get_all_app_settings()
                if "admin_pass_hash" in stored:
                    legacy_hash = stored["admin_pass_hash"][0]
            finally:
                await tmp_db.close()

        await self.auth_db.ensure_bootstrap(
            default_db_path=str(self.base_settings.database_path),
            admin_user=self.base_settings.admin_user,
            admin_pass=self.base_settings.admin_pass,
            existing_pass_hash=legacy_hash,
        )

        if not self.base_settings.mock_mode and not legacy_hash and self.base_settings.admin_pass == "admin":
            logger.warning(
                "SECURITY WARNING: Default ADMIN_PASS='admin' was used to bootstrap superadmin! "
                "Please change the password immediately under Settings."
            )

        tenants = await self.auth_db.list_tenants()
        for t in tenants:
            if t["active"]:
                await self.start_tenant(t)

    async def stop_all(self) -> None:
        for tid in list(self._runtimes_by_id.keys()):
            await self.stop_tenant(tid)

    def get_runtime(self, tenant_id: int) -> TenantRuntime | None:
        return self._runtimes_by_id.get(tenant_id)

    def get_runtime_by_slug(self, slug: str) -> TenantRuntime | None:
        return self._runtimes_by_slug.get(slug.strip().lower())

    def default_runtime(self) -> TenantRuntime | None:
        rt = self._runtimes_by_slug.get("default")
        if rt is not None:
            return rt
        return next(iter(self._runtimes_by_id.values()), None)

    def all_runtimes(self) -> list[TenantRuntime]:
        return list(self._runtimes_by_id.values())

    def total_sse_clients(self) -> int:
        return sum(rt.broadcaster.subscriber_count() for rt in self._runtimes_by_id.values())

    def new_tenant_db_path(self, slug: str) -> str:
        self.tenants_dir.mkdir(parents=True, exist_ok=True)
        return str(self.tenants_dir / f"{slug.strip().lower()}.db")
