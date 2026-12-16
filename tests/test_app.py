"""Automated tests for 3CX V20 Wallboard backend, engine, auth, and SSE."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.auth import TokenManager
from app.broadcaster import SSEBroadcaster, compute_state_hash
from app.collector import RawPbxData
from app.config import Settings
from app.database import Database
from app.engine import StateEngine, parse_duration_seconds
from app.main import create_app
from app.models import BoardCreate, WallboardState


def _basic_auth_header(user: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return {
        "Authorization": f"Basic {token}",
        "X-Requested-With": "SwitchBoard",
    }


def test_parse_duration_seconds():
    assert parse_duration_seconds(42) == 42
    assert parse_duration_seconds("PT1M15S") == 75
    assert parse_duration_seconds("00:02:05") == 125
    assert parse_duration_seconds("01:30") == 90
    assert parse_duration_seconds(None) == 0


def test_state_hash_ignores_updated_at():
    s1 = WallboardState(
        board_slug="main",
        board_name="Main",
        updated_at="2026-12-07T10:00:00Z",
        pbx_connected=True,
        mock_mode=True,
    )
    s2 = s1.model_copy(update={"updated_at": "2026-12-07T10:00:03Z"})
    assert compute_state_hash(s1) == compute_state_hash(s2)

    s3 = s1.model_copy(update={"pbx_connected": False})
    assert compute_state_hash(s1) != compute_state_hash(s3)


def test_token_manager_caches_and_retries_401():
    token_calls = 0
    api_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls, api_calls
        if request.url.path == "/connect/token":
            token_calls += 1
            return httpx.Response(
                200,
                json={"access_token": f"tok-{token_calls}", "expires_in": 3600},
            )
        if request.url.path == "/xapi/v1/Queues":
            api_calls += 1
            if api_calls == 1:
                return httpx.Response(401, json={"error": "expired"})
            assert request.headers["Authorization"] == "Bearer tok-2"
            return httpx.Response(200, json={"value": [{"Number": "800", "Name": "Support"}]})
        return httpx.Response(404)

    async def run():
        settings = Settings(
            THREECX_URL="https://pbx.test",
            THREECX_CLIENT_ID="cid",
            THREECX_API_KEY="secret",
            MOCK_MODE=False,
        )
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            tm = TokenManager(settings, client)
            data = await tm.request_json("GET", "/xapi/v1/Queues")
            assert data["value"][0]["Number"] == "800"
            assert token_calls == 2
            assert api_calls == 2
            # Second call should use cached tok-2 without another token fetch
            data2 = await tm.request_json("GET", "/xapi/v1/Queues")
            assert len(data2["value"]) == 1
            assert token_calls == 2

    asyncio.run(run())


def test_engine_kpis_and_alerts(tmp_path: Path):
    async def run():
        db = Database(tmp_path / "engine.db")
        await db.connect()
        board = await db.create_board(
            BoardCreate(
                slug="support",
                name="Support",
                queue_numbers=["800"],
                wait_warn_sec=30,
                wait_crit_sec=60,
                queue_len_warn=2,
                queue_len_crit=4,
                sla_target_sec=20,
            )
        )
        raw = RawPbxData(
            pbx_connected=True,
            mock_mode=False,
            queues=[
                {
                    "Number": "800",
                    "Name": "Support DE",
                    "Agents": [
                        {"Number": "101", "Name": "Alice", "LoggedIn": True},
                        {"Number": "102", "Name": "Bob", "LoggedIn": True},
                    ],
                },
                {
                    "Number": "801",
                    "Name": "Sales",
                    "Agents": [{"Number": "103", "Name": "Charlie", "LoggedIn": True}],
                },
            ],
            users=[
                {"Number": "101", "DisplayName": "Alice", "CurrentProfileName": "Available"},
                {"Number": "102", "DisplayName": "Bob", "CurrentProfileName": "Talking"},
            ],
            active_calls=[
                {"Status": "Waiting", "QueueNumber": "800", "WaitSeconds": 75},
                {"Status": "Waiting", "QueueNumber": "800", "WaitSeconds": 15},
                {"Status": "Talking", "QueueNumber": "800", "AgentNumber": "102", "DurationSeconds": 50},
            ],
            call_history_today=[
                {"QueueNumber": "800", "Status": "Answered", "WaitSeconds": 10},
                {"QueueNumber": "800", "Status": "Answered", "WaitSeconds": 30},
            ],
            abandoned_calls_today=[
                {"QueueNumber": "800", "WaitSeconds": 40},
            ],
        )
        async with httpx.AsyncClient() as client:
            engine = StateEngine(db, client)
            state = await engine.build_board_state(board, raw)

        await db.close()
        assert state.alert_level == "critical"
        assert state.summary.waiting_calls == 2
        assert state.summary.longest_wait_seconds == 75
        assert state.summary.active_calls == 1
        assert state.summary.available_agents == 1
        assert state.summary.busy_agents == 1
        assert state.summary.answered_today == 2
        assert state.summary.abandoned_today == 1
        assert state.summary.avg_wait_seconds_today == 20
        assert state.summary.abandon_rate_pct == 33.3
        # 1 out of 3 total calls answered within 20s => 33.3%
        assert state.summary.sla_pct == 33.3
        assert len(state.queues) == 1
        assert any(a.code == "wait_time_critical" for a in state.alerts)
        assert any(a.code == "queue_length_warning" for a in state.alerts)

    asyncio.run(run())


def test_app_endpoints_admin_crud_and_sse(tmp_path: Path):
    settings = Settings(
        MOCK_MODE=True,
        ADMIN_USER="admin",
        ADMIN_PASS="secret123",
        DATABASE_PATH=str(tmp_path / "wallboard.db"),
        FAST_POLL_INTERVAL_SEC=10.0,
        SLOW_POLL_INTERVAL_SEC=60.0,
        HEARTBEAT_INTERVAL_SEC=1.0,
    )
    app = create_app(settings)
    headers = _basic_auth_header("admin", "secret123")

    with TestClient(app) as client:
        # Health check works without auth and exposes no secrets
        health = client.get("/health")
        assert health.status_code == 200
        hdata = health.json()
        assert hdata["pbx_connected"] is True
        assert hdata["mock_mode"] is True
        assert "THREECX_API_KEY" not in json.dumps(hdata)

        # Admin page redirects to /login when unauthenticated; API returns 401
        admin_redir = client.get("/admin", follow_redirects=False)
        assert admin_redir.status_code == 302
        assert admin_redir.headers["location"] == "/login"
        assert client.get("/login").status_code == 200
        assert client.get("/api/admin/boards").status_code == 401

        # Admin list contains seeded default board 'main'
        boards_resp = client.get("/api/admin/boards", headers=headers)
        assert boards_resp.status_code == 200
        boards = boards_resp.json()
        assert len(boards) == 1
        main_board = boards[0]
        assert main_board["slug"] == "main"

        # Invalid key on kiosk route is rejected with 403
        assert client.get("/board/main?key=wrong").status_code == 403
        assert client.get("/api/stream/main?key=wrong").status_code == 403

        # Valid key serves Wallboard HTML
        wb_html = client.get(f"/board/main?key={main_board['read_only_token']}")
        assert wb_html.status_code == 200
        assert "Wartende Anrufe" in wb_html.text

        # Create a new board via Admin API
        create_resp = client.post(
            "/api/admin/boards",
            headers=headers,
            json={
                "slug": "sales-tv",
                "name": "Vertrieb TV",
                "queue_numbers": ["801"],
                "wait_warn_sec": 30,
                "wait_crit_sec": 60,
            },
        )
        assert create_resp.status_code == 201
        sales_board = create_resp.json()
        assert sales_board["slug"] == "sales-tv"

        # Stream SSE returns initial state + heartbeat frame
        with client.stream(
            "GET",
            f"/api/stream/sales-tv?key={sales_board['read_only_token']}",
        ) as sse_resp:
            assert sse_resp.status_code == 200
            events = []
            for line in sse_resp.iter_lines():
                if line.startswith("event:"):
                    events.append(line.split(":", 1)[1].strip())
                if "state" in events and "heartbeat" in events:
                    break
            assert "state" in events
            assert "heartbeat" in events

        # Admin pbx-status returns sanitized system health, trunks, services, events
        pbx_st = client.get("/api/admin/pbx-status", headers=headers)
        assert pbx_st.status_code == 200
        pdata = pbx_st.json()
        assert pdata["pbx_connected"] is True
        assert pdata["system"]["license_active"] is True
        assert len(pdata["trunks"]) >= 1
        assert len(pdata["services"]) >= 1
        assert "LicenseKey" not in json.dumps(pdata)

        # Long-term reporting (queue-only overview & CSV)
        rep = client.get("/api/admin/reports/overview", headers=headers)
        assert rep.status_code == 200
        rdata = rep.json()
        assert rdata["summary"]["total_calls"] > 0
        assert len(rdata["queues"]) >= 1
        assert len(rdata["heatmap"]) >= 1
        assert "agents" not in rdata

        csv_resp = client.get("/api/admin/reports/export.csv", headers=headers)
        assert csv_resp.status_code == 200
        assert "Queue-Auswertung" in csv_resp.text

        # Audited agent report rejects missing/too-short reason
        bad_agent = client.post(
            "/api/admin/reports/agents",
            headers=headers,
            json={
                "date_from": rdata["date_from"],
                "date_to": rdata["date_to"],
                "reason": "kurz",
            },
        )
        assert bad_agent.status_code == 422

        # Audited agent report succeeds with valid reason and writes audit_log
        ok_agent = client.post(
            "/api/admin/reports/agents",
            headers=headers,
            json={
                "date_from": rdata["date_from"],
                "date_to": rdata["date_to"],
                "reason": "Qualitaetspruefung Support-Queue KW49 laut Abteilungsleitung",
            },
        )
        assert ok_agent.status_code == 200
        adata = ok_agent.json()
        assert adata["audit_id"] >= 1
        assert len(adata["agents"]) >= 1

        audit_logs = client.get("/api/admin/reports/audit-log", headers=headers).json()
        assert len(audit_logs) == 1
        assert audit_logs[0]["admin_user"] == "admin"
        assert "Qualitaetspruefung" in audit_logs[0]["reason"]

        # Schedule CRUD
        sched_create = client.post(
            "/api/admin/reports/schedules",
            headers=headers,
            json={
                "name": "Tagesbericht Support",
                "frequency": "daily",
                "send_time": "18:00",
                "webhook_url": "https://hooks.example.test/report",
            },
        )
        assert sched_create.status_code == 201
        sched_id = sched_create.json()["id"]
        assert client.delete(f"/api/admin/reports/schedules/{sched_id}", headers=headers).status_code == 204

        # Devices & Security + Routing & Sites + Extended Reports
        dev_sec = client.get("/api/admin/devices-security", headers=headers)
        assert dev_sec.status_code == 200
        ds_data = dev_sec.json()
        assert len(ds_data["sbcs"]) >= 1
        assert len(ds_data["devices"]) >= 1
        assert "PhoneWebPassword" not in json.dumps(ds_data)
        assert "ProvisionLink" not in json.dumps(ds_data)

        routing = client.get("/api/admin/routing-sites", headers=headers)
        assert routing.status_code == 200
        assert len(routing.json()["groups"]) >= 1
        assert len(routing.json()["inbound_rules"]) >= 1

        ext_rep = client.get("/api/admin/reports/extended", headers=headers)
        assert ext_rep.status_code == 200
        assert "callbacks_count" in ext_rep.json()

        # Holiday apply in Mock Mode skips duplicates and creates new entries + audit log
        hol_apply = client.post(
            "/api/admin/holidays/apply",
            headers=headers,
            json={
                "year": 2027,
                "state": "BY",
                "groups": ["GRP0000"],
                "holidays": [
                    {"name": "Neujahr", "day": 1, "month": 1, "year": 2027},
                    {"name": "Karfreitag", "day": 26, "month": 3, "year": 2027},
                ],
            },
        )
        assert hol_apply.status_code == 200
        hres = hol_apply.json()
        assert hres["skipped"] == 1
        assert hres["created"] == 1

        # Group state save, holiday delete, and teamleiter control endpoints (Mock Mode)
        gs = client.put(
            "/api/admin/holidays/group-state",
            headers=headers,
            json={"group_number": "GRP0000", "state_code": "BY"},
        )
        assert gs.status_code == 200
        rs_after = client.get("/api/admin/routing-sites", headers=headers).json()
        assert rs_after["groups"][0]["saved_state"] == "BY"

        assert client.delete("/api/admin/holidays/1", headers=headers).status_code == 200
        ctrl_agents = client.get("/api/admin/team-control/agents", headers=headers)
        assert ctrl_agents.status_code == 200 and len(ctrl_agents.json()) >= 1
        assert client.post(
            "/api/admin/team-control/agent-status",
            headers=headers,
            json={"extension": "101", "logged_in": False},
        ).status_code == 200
        assert client.post(
            "/api/admin/team-control/group-hours",
            headers=headers,
            json={"group_number": "GRP0000", "mode": "ForceClosed"},
        ).status_code == 200

        # v1.1 Security Actions (Blocklist search/unblock & Spam number add/delete) + Multi-Country Holidays + Backups
        assert len(pdata.get("backups", [])) >= 1
        assert "DownloadLink" not in json.dumps(pdata)
        bl_search = client.get("/api/admin/security/blocklist?q=198.51", headers=headers)
        assert bl_search.status_code == 200 and len(bl_search.json()) == 1
        assert client.delete("/api/admin/security/blocklist/1?ip=198.51.100.23", headers=headers).status_code == 200
        assert client.post(
            "/api/admin/security/blacklist-numbers",
            headers=headers,
            json={"caller_id": "+49123456789", "description": "Spam test"},
        ).status_code == 201
        assert client.delete("/api/admin/security/blacklist-numbers/+49123456789", headers=headers).status_code == 200
        hcfg = client.get("/api/admin/holidays/config", headers=headers)
        assert hcfg.status_code == 200 and "DE" in [c["code"] for c in hcfg.json()["countries"]]

        # v1.2 Spam Check + 7-day SQLite Cache
        sc1 = client.post("/api/admin/security/spam-check", headers=headers, json={"number": "+49 158 88492547"})
        assert sc1.status_code == 200
        assert sc1.json()["risk_level"] == "high"
        assert sc1.json()["cached"] is False
        sc2 = client.post("/api/admin/security/spam-check", headers=headers, json={"number": "+4915888492547"})
        assert sc2.status_code == 200 and sc2.json()["cached"] is True

        # v1.3 Encrypted Settings (Fernet at rest + PBKDF2 admin password + zero-leak GET)
        upd_set = client.put(
            "/api/admin/settings",
            headers=headers,
            json={
                "spam_provider": "ipqs",
                "spam_api_key": "super-secret-ipqs-token-xyz",
                "ui_language": "en",
                "contacts_sync_interval_min": 180,
                "admin_pass": "new-strong-password-2026",
            },
        )
        assert upd_set.status_code == 200

        # Old password must now be rejected with 401; new PBKDF2 password works
        assert client.get("/api/admin/settings", headers=headers).status_code == 401
        new_headers = _basic_auth_header("admin", "new-strong-password-2026")
        get_set = client.get("/api/admin/settings", headers=new_headers)
        assert get_set.status_code == 200
        sdata = get_set.json()
        assert sdata["has_spam_api_key"] is True
        assert sdata["has_custom_admin_pass"] is True
        assert sdata["ui_language"] == "en"
        assert sdata["contacts_sync_interval_min"] == 180
        assert "super-secret-ipqs-token-xyz" not in json.dumps(sdata)
        assert "new-strong-password-2026" not in json.dumps(sdata)

        # Verify raw SQLite DB does NOT contain plaintext secret or plaintext password
        db_bytes = (tmp_path / "wallboard.db").read_bytes()
        assert b"super-secret-ipqs-token-xyz" not in db_bytes
        assert b"new-strong-password-2026" not in db_bytes

        # Contacts CRUD + Local SQLite Cache + Sync + Sort/Letter + 3CX CSV Export & Duplicate-Safe Import
        cl = client.get("/api/admin/contacts?sort=company", headers=new_headers).json()
        assert cl["total"] >= 2
        assert cl["cached"] is True
        assert cl["sync_interval_min"] == 180
        csync = client.post("/api/admin/contacts/sync", headers=new_headers)
        assert csync.status_code == 200 and csync.json()["ok"] is True
        cl_letter = client.get("/api/admin/contacts?sort=lastname&letter=M", headers=new_headers).json()
        assert cl_letter["total"] >= 0
        cexp = client.get("/api/admin/contacts/export.csv", headers=new_headers)
        assert cexp.status_code == 200
        assert "FirstName,LastName,Company,Mobile" in cexp.text
        created_c = client.post(
            "/api/admin/contacts",
            headers=new_headers,
            json={"first_name": "Lisa", "last_name": "Test", "company_name": "Test AG", "business": "+4930111", "tag": "VIP"},
        )
        assert created_c.status_code == 201
        cid = created_c.json()["id"]
        assert client.patch(f"/api/admin/contacts/{cid}", headers=new_headers, json={"first_name": "Lisa", "last_name": "Neu"}).status_code == 200
        assert client.delete(f"/api/admin/contacts/{cid}", headers=new_headers).status_code == 200
        imp = client.post(
            "/api/admin/contacts/import-csv",
            headers=new_headers,
            json={"csv_text": "Vorname;Nachname;Firma;Telefon\nTom;Mueller;Demo GmbH;+4930222", "skip_duplicates": True},
        )
        assert imp.status_code == 200 and imp.json()["created"] == 1
        imp_dup = client.post(
            "/api/admin/contacts/import-csv",
            headers=new_headers,
            json={"csv_text": "FirstName,LastName,Company,Business\nTom,Mueller,Demo GmbH,+4930222", "skip_duplicates": True},
        )
        assert imp_dup.status_code == 200 and imp_dup.json()["skipped"] == 1

        users_p = client.get("/api/admin/team-control/users", headers=new_headers).json()
        assert len(users_p) >= 1
        assert client.post(
            "/api/admin/team-control/user-profile",
            headers=new_headers,
            json={"extension": users_p[0]["extension"], "profile": "Out of office"},
        ).status_code == 200
        assert "emergency_locations" in client.get("/api/admin/routing-sites", headers=new_headers).json()
        assert "queue_staffing" in client.get("/api/admin/reports/extended", headers=new_headers).json()

        # Delete created board (using new password)
        del_resp = client.delete("/api/admin/boards/sales-tv", headers=new_headers)
        assert del_resp.status_code == 204


def test_security_controls(tmp_path: Path):
    """Regression tests for CSRF, headers, static isolation, SSRF, path traversal, CSV injection, and rate limiting."""
    from app.security import sanitize_csv_cell

    # CSV formula injection neutralization (while keeping valid E.164 numbers intact)
    assert sanitize_csv_cell("=CMD|' /C calc'!A0").startswith("'")
    assert sanitize_csv_cell("@SUM(1+1)").startswith("'")
    assert sanitize_csv_cell("+cmd|' /C calc'!A0").startswith("'")
    assert sanitize_csv_cell("+4930123456") == "+4930123456"

    settings = Settings(
        MOCK_MODE=True,
        ADMIN_USER="admin",
        ADMIN_PASS="StrongPass2026!",
        THREECX_URL="https://pbx.example.com",
        THREECX_CLIENT_ID="cid",
        THREECX_API_KEY="stored-3cx-secret",
        DATABASE_PATH=str(tmp_path / "sec.db"),
        FAST_POLL_INTERVAL_SEC=10.0,
        SLOW_POLL_INTERVAL_SEC=60.0,
    )
    app = create_app(settings)
    headers = _basic_auth_header("admin", "StrongPass2026!")
    raw_auth_only = {"Authorization": headers["Authorization"]}

    with TestClient(app) as client:
        # 1. Security headers present on responses
        h = client.get("/health")
        assert h.headers.get("x-frame-options") == "DENY"
        assert h.headers.get("x-content-type-options") == "nosniff"
        assert h.headers.get("referrer-policy") == "no-referrer"
        assert "frame-ancestors 'none'" in (h.headers.get("content-security-policy") or "")

        # 2. Templates are no longer exposed under /static/
        assert client.get("/static/admin.html").status_code == 404
        assert client.get("/static/wallboard.html").status_code == 404

        # 3. CSRF protection blocks simple cross-site POST (no X-Requested-With & non-JSON Content-Type) or cross-site Sec-Fetch-Site
        csrf_no_hdr = client.post(
            "/api/admin/boards",
            headers={**raw_auth_only, "Content-Type": "text/plain"},
            content='{"slug": "csrf-test", "name": "CSRF"}',
        )
        assert csrf_no_hdr.status_code == 403
        csrf_cross = client.post(
            "/api/admin/boards",
            headers={**headers, "Sec-Fetch-Site": "cross-site"},
            json={"slug": "csrf-test", "name": "CSRF"},
        )
        assert csrf_cross.status_code == 403

        # 4. Path traversal blocked on BlackListNumbers DELETE
        trav = client.delete(
            "/api/admin/security/blacklist-numbers/..%2FUsers(1)",
            headers=headers,
        )
        assert trav.status_code == 400

        # 5. SSRF blocked for loopback / cloud metadata in board webhooks and test-3cx
        ssrf_board = client.post(
            "/api/admin/boards",
            headers=headers,
            json={"slug": "ssrf-b", "name": "SSRF", "webhook_url": "http://169.254.169.254/latest/meta-data"},
        )
        assert ssrf_board.status_code == 422

        ssrf_3cx = client.post(
            "/api/admin/settings/test-3cx",
            headers=headers,
            json={"threecx_url": "http://127.0.0.1:8080"},
        )
        assert ssrf_3cx.status_code == 400

        # 6. Secret exfiltration blocked: changing threecx_url without re-supplying threecx_api_key is rejected
        exfil_test = client.post(
            "/api/admin/settings/test-3cx",
            headers=headers,
            json={"threecx_url": "https://attacker.example.com"},
        )
        assert exfil_test.status_code == 400

        exfil_put = client.put(
            "/api/admin/settings",
            headers=headers,
            json={"threecx_url": "https://attacker.example.com"},
        )
        assert exfil_put.status_code == 400

        # 7. Basic Auth rate limiting returns 429 after 10 failures
        bad_headers = _basic_auth_header("admin", "wrong-pass")
        for _ in range(10):
            assert client.get("/api/admin/boards", headers=bad_headers).status_code == 401
        assert client.get("/api/admin/boards", headers=bad_headers).status_code == 429


def test_multi_tenant_isolation_and_rbac(tmp_path: Path):
    """Verify multi-tenant DB isolation, cookie session login/logout, tenant switching, and RBAC."""
    settings = Settings(
        MOCK_MODE=True,
        ADMIN_USER="superadmin",
        ADMIN_PASS="SuperSecret2026!",
        DATABASE_PATH=str(tmp_path / "wallboard.db"),
        FAST_POLL_INTERVAL_SEC=10.0,
        SLOW_POLL_INTERVAL_SEC=60.0,
    )
    app = create_app(settings)
    xrw = {"X-Requested-With": "SwitchBoard"}

    with TestClient(app) as client:
        # 1. Cookie session login as superadmin
        login_res = client.post(
            "/api/auth/login",
            headers=xrw,
            json={"username": "superadmin", "password": "SuperSecret2026!"},
        )
        assert login_res.status_code == 200
        assert "sb_session" in client.cookies
        assert client.get("/admin").status_code == 200

        me = client.get("/api/auth/me").json()
        assert me["user"]["role"] == "superadmin"
        assert me["tenant"]["slug"] == "default"

        # 2. Superadmin creates a second isolated tenant 'kunde-b' with its own admin
        ct = client.post(
            "/api/admin/tenants",
            headers=xrw,
            json={
                "slug": "kunde-b",
                "name": "Kunde B GmbH",
                "mock_mode": True,
                "admin_username": "admin-b",
                "admin_password": "KundeBPass2026!",
            },
        )
        assert ct.status_code == 201
        tenant_b = ct.json()
        assert tenant_b["slug"] == "kunde-b"

        # Create a board in 'default' tenant
        b_def = client.post(
            "/api/admin/boards",
            headers=xrw,
            json={"slug": "only-default", "name": "Nur Default"},
        )
        assert b_def.status_code == 201
        default_token = b_def.json()["read_only_token"]

        # 3. Switch superadmin session to 'kunde-b' -> 'only-default' MUST NOT exist there!
        sw = client.post("/api/auth/switch-tenant", headers=xrw, json={"tenant_id": tenant_b["id"]})
        assert sw.status_code == 200
        b_list_b = client.get("/api/admin/boards").json()
        assert all(b["slug"] != "only-default" for b in b_list_b)
        b_main_token = b_list_b[0]["read_only_token"]

        # Tenant B kiosk URL works with B's token and rejects default's token
        assert client.get(f"/t/kunde-b/board/main?key={b_main_token}").status_code == 200
        assert client.get(f"/t/kunde-b/board/main?key={default_token}").status_code == 403

        # 4. Logout superadmin and log in as Tenant B admin ('admin-b')
        assert client.post("/api/auth/logout", headers=xrw).status_code == 200
        assert client.get("/api/admin/boards").status_code == 401

        login_b = client.post(
            "/api/auth/login",
            headers=xrw,
            json={"username": "admin-b", "password": "KundeBPass2026!"},
        )
        assert login_b.status_code == 200
        assert login_b.json()["tenant"]["slug"] == "kunde-b"

        # Tenant admin CANNOT access superadmin tenant routes
        assert client.get("/api/admin/tenants").status_code == 403
        assert client.post("/api/auth/switch-tenant", headers=xrw, json={"tenant_id": 1}).status_code == 403

        # Tenant admin CAN create a teamlead user in their own tenant
        cu = client.post(
            "/api/admin/users",
            headers=xrw,
            json={"username": "tl-b", "display_name": "Teamleiter B", "password": "TeamPass2026!", "role": "teamlead"},
        )
        assert cu.status_code == 201

        # 5. Teamlead RBAC: can view boards/status, CANNOT access settings or users
        tl_headers = _basic_auth_header("tl-b", "TeamPass2026!")
        client.cookies.clear()
        assert client.get("/api/admin/boards", headers=tl_headers).status_code == 200
        assert client.get("/api/admin/settings", headers=tl_headers).status_code == 403
        assert client.get("/api/admin/users", headers=tl_headers).status_code == 403

        # 6. Superadmin deletes 'kunde-b' cleanly
        sa_headers = _basic_auth_header("superadmin", "SuperSecret2026!")
        assert client.delete(f"/api/admin/tenants/{tenant_b['id']}", headers=sa_headers).status_code == 204
        assert client.get(f"/t/kunde-b/board/main?key={b_main_token}").status_code == 403
