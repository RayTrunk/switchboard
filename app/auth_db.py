"""Central multi-tenant authentication, RBAC, and session store (SQLite WAL)."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from app.crypto import hash_password


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso(dt: datetime | None = None) -> str:
    return (dt or _utc_now()).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS tenants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    db_path TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id INTEGER REFERENCES tenants(id) ON DELETE CASCADE,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('superadmin', 'admin', 'teamlead')),
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    active_tenant_id INTEGER REFERENCES tenants(id) ON DELETE SET NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    client_ip TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_users_tenant ON users(tenant_id);
"""


class AuthDatabase:
    """Async SQLite store for tenants, users, roles, and login sessions."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self.db_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(SCHEMA_SQL)
        await self._conn.commit()
        await self.prune_expired_sessions()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("AuthDatabase is not connected.")
        return self._conn

    # ------------------------------------------------------------------
    # Bootstrap / Migration from Single-Tenant
    # ------------------------------------------------------------------

    async def ensure_bootstrap(
        self,
        *,
        default_db_path: str,
        admin_user: str,
        admin_pass: str,
        existing_pass_hash: str = "",
    ) -> dict[str, Any]:
        """Ensure the default tenant and initial superadmin exist (idempotent)."""
        default_tenant = await self.get_tenant_by_slug("default")
        if default_tenant is None:
            default_tenant = await self.create_tenant(
                slug="default",
                name="Standard-Mandant",
                db_path=str(default_db_path),
            )

        async with self.conn.execute("SELECT COUNT(*) AS cnt FROM users") as cur:
            row = await cur.fetchone()
            user_count = int(row["cnt"]) if row else 0

        if user_count == 0:
            pw_hash = existing_pass_hash.strip() or hash_password(admin_pass)
            await self.create_user(
                username=admin_user,
                display_name="Super-Admin",
                password_hash=pw_hash,
                role="superadmin",
                tenant_id=default_tenant["id"],
            )
        return default_tenant

    # ------------------------------------------------------------------
    # Tenants
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_tenant(row: aiosqlite.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "slug": str(row["slug"]),
            "name": str(row["name"]),
            "db_path": str(row["db_path"]),
            "active": bool(row["active"]),
            "created_at": str(row["created_at"]),
        }

    async def list_tenants(self) -> list[dict[str, Any]]:
        async with self.conn.execute("SELECT * FROM tenants ORDER BY id ASC") as cur:
            rows = await cur.fetchall()
        return [self._row_to_tenant(r) for r in rows]

    async def get_tenant(self, tenant_id: int) -> dict[str, Any] | None:
        async with self.conn.execute("SELECT * FROM tenants WHERE id = ?", (tenant_id,)) as cur:
            row = await cur.fetchone()
        return self._row_to_tenant(row) if row else None

    async def get_tenant_by_slug(self, slug: str) -> dict[str, Any] | None:
        async with self.conn.execute(
            "SELECT * FROM tenants WHERE slug = ?", (slug.strip().lower(),)
        ) as cur:
            row = await cur.fetchone()
        return self._row_to_tenant(row) if row else None

    async def create_tenant(self, *, slug: str, name: str, db_path: str) -> dict[str, Any]:
        now = _utc_iso()
        cur = await self.conn.execute(
            "INSERT INTO tenants (slug, name, db_path, active, created_at) VALUES (?, ?, ?, 1, ?)",
            (slug.strip().lower(), name.strip(), str(db_path), now),
        )
        await self.conn.commit()
        created = await self.get_tenant(int(cur.lastrowid))
        assert created is not None
        return created

    async def update_tenant(
        self, tenant_id: int, *, name: str | None = None, active: bool | None = None
    ) -> dict[str, Any] | None:
        existing = await self.get_tenant(tenant_id)
        if existing is None:
            return None
        new_name = name.strip() if name is not None else existing["name"]
        new_active = int(bool(active)) if active is not None else int(existing["active"])
        await self.conn.execute(
            "UPDATE tenants SET name = ?, active = ? WHERE id = ?",
            (new_name, new_active, tenant_id),
        )
        await self.conn.commit()
        return await self.get_tenant(tenant_id)

    async def delete_tenant(self, tenant_id: int) -> bool:
        cur = await self.conn.execute("DELETE FROM tenants WHERE id = ?", (tenant_id,))
        await self.conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Users
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_user(row: aiosqlite.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "tenant_id": int(row["tenant_id"]) if row["tenant_id"] is not None else None,
            "username": str(row["username"]),
            "display_name": str(row["display_name"] or ""),
            "password_hash": str(row["password_hash"]),
            "role": str(row["role"]),
            "active": bool(row["active"]),
            "created_at": str(row["created_at"]),
            "last_login_at": str(row["last_login_at"]) if row["last_login_at"] else None,
        }

    async def list_users(self, tenant_id: int | None = None) -> list[dict[str, Any]]:
        if tenant_id is not None:
            sql = "SELECT * FROM users WHERE tenant_id = ? ORDER BY id ASC"
            params: tuple[Any, ...] = (tenant_id,)
        else:
            sql = "SELECT * FROM users ORDER BY id ASC"
            params = ()
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [self._row_to_user(r) for r in rows]

    async def get_user(self, user_id: int) -> dict[str, Any] | None:
        async with self.conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
        return self._row_to_user(row) if row else None

    async def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        async with self.conn.execute(
            "SELECT * FROM users WHERE lower(username) = lower(?)", (username.strip(),)
        ) as cur:
            row = await cur.fetchone()
        return self._row_to_user(row) if row else None

    async def create_user(
        self,
        *,
        username: str,
        display_name: str,
        password_hash: str,
        role: str,
        tenant_id: int | None,
        active: bool = True,
    ) -> dict[str, Any]:
        now = _utc_iso()
        cur = await self.conn.execute(
            """
            INSERT INTO users (tenant_id, username, display_name, password_hash, role, active, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (tenant_id, username.strip().lower(), display_name.strip(), password_hash, role, int(active), now),
        )
        await self.conn.commit()
        created = await self.get_user(int(cur.lastrowid))
        assert created is not None
        return created

    async def update_user(
        self,
        user_id: int,
        *,
        username: str | None = None,
        display_name: str | None = None,
        password_hash: str | None = None,
        role: str | None = None,
        active: bool | None = None,
        tenant_id: int | None = None,
        update_tenant: bool = False,
    ) -> dict[str, Any] | None:
        existing = await self.get_user(user_id)
        if existing is None:
            return None
        new_username = username.strip().lower() if username is not None else existing["username"]
        new_display = display_name.strip() if display_name is not None else existing["display_name"]
        new_hash = password_hash if password_hash is not None else existing["password_hash"]
        new_role = role if role is not None else existing["role"]
        new_active = int(bool(active)) if active is not None else int(existing["active"])
        new_tenant = tenant_id if update_tenant else existing["tenant_id"]
        await self.conn.execute(
            """
            UPDATE users
            SET username = ?, display_name = ?, password_hash = ?, role = ?, active = ?, tenant_id = ?
            WHERE id = ?
            """,
            (new_username, new_display, new_hash, new_role, new_active, new_tenant, user_id),
        )
        await self.conn.commit()
        return await self.get_user(user_id)

    async def delete_user(self, user_id: int) -> bool:
        cur = await self.conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        await self.conn.commit()
        return cur.rowcount > 0

    async def touch_last_login(self, user_id: int) -> None:
        await self.conn.execute(
            "UPDATE users SET last_login_at = ? WHERE id = ?",
            (_utc_iso(), user_id),
        )
        await self.conn.commit()

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------

    async def create_session(
        self,
        *,
        user_id: int,
        active_tenant_id: int | None,
        client_ip: str = "",
        ttl_hours: int = 12,
    ) -> str:
        raw_token = secrets.token_urlsafe(32)
        token_hash = _hash_session_token(raw_token)
        now = _utc_now()
        expires = now + timedelta(hours=ttl_hours)
        await self.conn.execute(
            """
            INSERT INTO sessions (token_hash, user_id, active_tenant_id, expires_at, created_at, client_ip)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (token_hash, user_id, active_tenant_id, _utc_iso(expires), _utc_iso(now), client_ip),
        )
        await self.conn.commit()
        return raw_token

    async def get_session(self, raw_token: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        if not raw_token:
            return None
        token_hash = _hash_session_token(raw_token)
        async with self.conn.execute(
            "SELECT * FROM sessions WHERE token_hash = ?", (token_hash,)
        ) as cur:
            srow = await cur.fetchone()
        if srow is None:
            return None
        if str(srow["expires_at"]) <= _utc_iso():
            await self.conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
            await self.conn.commit()
            return None
        user = await self.get_user(int(srow["user_id"]))
        if user is None or not user["active"]:
            return None
        session_dict = {
            "token_hash": str(srow["token_hash"]),
            "user_id": int(srow["user_id"]),
            "active_tenant_id": int(srow["active_tenant_id"]) if srow["active_tenant_id"] is not None else None,
            "expires_at": str(srow["expires_at"]),
            "created_at": str(srow["created_at"]),
        }
        return session_dict, user

    async def set_session_tenant(self, raw_token: str, tenant_id: int) -> None:
        token_hash = _hash_session_token(raw_token)
        await self.conn.execute(
            "UPDATE sessions SET active_tenant_id = ? WHERE token_hash = ?",
            (tenant_id, token_hash),
        )
        await self.conn.commit()

    async def delete_session(self, raw_token: str) -> None:
        if not raw_token:
            return
        await self.conn.execute(
            "DELETE FROM sessions WHERE token_hash = ?",
            (_hash_session_token(raw_token),),
        )
        await self.conn.commit()

    async def delete_user_sessions(self, user_id: int) -> None:
        await self.conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        await self.conn.commit()

    async def prune_expired_sessions(self) -> None:
        await self.conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (_utc_iso(),))
        await self.conn.commit()
