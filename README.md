# SwitchBoard

**Open-Source 24/7 Wallboard & Admin Command Center for 3CX V20** by Rainer Trunk — lightweight, self-hosted, and privacy-first.

[English](README.md) · [Deutsch](README.de.md)

Built with **Python 3.12+ / FastAPI**, **SQLite (WAL)**, and pure **HTML5 / CSS / Vanilla JS** (single artifact with zero Node.js/Webpack build overhead, styled after Apple Human Interface Guidelines with Liquid Glass on the functional layer).

> **Disclaimer:** Unofficial open-source community project — not affiliated with, endorsed by, or officially supported by 3CX Ltd. All trademarks belong to their respective owners.

---

## Screenshots

### 24/7 Kiosk Wallboard (16:9 Dark Mode)
![SwitchBoard 16:9 Kiosk Wallboard](docs/screenshots/wallboard-kiosk.png)

### Admin Command Center — System Status & Live Trunks
![SwitchBoard Admin System Status](docs/screenshots/admin-status.png)

### Long-Term Reporting — Peak Heatmap & Daily Trend
![SwitchBoard Long-Term Reports and Heatmap](docs/screenshots/admin-reports.png)

---

## Features

### 1. 24/7 Kiosk Wallboard (`/board/{slug}?key={read_only_token}`)
- **Zero-scrollbar 16:9 Dark Mode** optimized for 1080p & 4K TV displays with crisp tabular numbers.
- **Live KPIs:** Waiting calls, longest wait time, active calls, available agents, abandon rate today, SLA %.
- **Queue table, live agent presence grid & hourly SVG trend chart.**
- **Visual & Webhook Alerts:** Configurable Warning/Critical thresholds with pulsing critical frame + optional MS Teams / generic JSON webhook with cooldown.
- **24/7 Resilience:** Server-Sent Events (SSE) with SHA-256 diff pushing, 15-second UTC heartbeats, >30s disconnect overlay, and automatic exponential-backoff reconnect (2s, 5s, 10s, 30s).

### 2. Multi-Tenant Admin Command Center (`/login` & `/admin`)
- **Multi-Tenant & RBAC (SWITCHBOARD-MM BETA):** Manage multiple isolated 3CX V20 PBXs in a single SwitchBoard instance — each tenant gets its own SQLite database (`data/tenants/<slug>.db`), isolated 3CX collector, encrypted settings, and dedicated Kiosk URLs (`/t/{tenant}/board/{slug}?key=...`, while `/board/{slug}?key=...` stays 100% compatible for the `default` tenant).
- **Session Login & Roles:** Clean Liquid-Glass login page (`/login`, `HttpOnly` session cookies) with **Super-Admin** (tenant switcher & management), **Tenant Admin** (full tenant settings & user management), and **Team Lead** (operations, reports, routing & phonebook without settings access).
- **Bilingual UI (DE / EN):** Instant German/English toggle in the topbar, login page, and wallboard (`?lang=en`), plus per-tenant default language in Settings.
- **3CX Connection Saver & Local Phonebook Cache:** 3-tier polling (Live / Health / 10-min Config cache), Smart-Idle throttling (30s when no wallboard/admin is open), 403/429 backoff, and a local SQLite **3CX Phonebook Cache** with configurable sync interval (default 2 h), manual sync button, instant write-through CRUD, A–Z filter, sorting, and official 3CX V20 CSV export/import.
- **Security Hardened:** CSRF protection, strict CSP & `X-Frame-Options: DENY`, SSRF URL validation, PBKDF2-SHA256 passwords, Fernet-encrypted secrets at rest, CSV formula neutralization, and Basic/Login rate limiting.
- **System Status:** 3CX version, license & maintenance expiry, concurrent calls vs. limit, registered extensions, SIP trunks (online/offline), 3CX services (status & RAM), **3CX Backups monitor**, live active calls, recent event logs, XAPI latency, and optional **24/7 IT-Health Webhook** (alerts on SBC/trunk/service outage, disk ≥ 85 %, or stale backups).
- **Devices & Security:** **SBCs** (branch offices), searchable **IP phones / SIP devices** (vendor, model, MAC, IP, firmware update badge), **searchable IP blocklist with 1-click unblock**, **add/remove blocked spam numbers**, and **3CX Admin Audit Log** *(device, SBC & backup tokens are strictly stripped before leaving the backend)*.
- **Long-Term Reporting (GDPR / Works-Council Friendly):**
  - Automatic day-by-day 30-day sync from 3CX `ReportCallLogData` into local SQLite (caller phone numbers are never stored).
  - Date & queue filters, period-over-period deltas, **Peak Heatmap** (Mon–Sun × 07:00–20:00), daily bar chart, Excel-ready **CSV export** (UTF-8 BOM / `;`), **PDF print layout**, extended 3CX reports (ring groups, callbacks, SLA breaches), and automated **webhook report schedules**.
  - **Audited Agent Report:** Per-agent metrics are hidden by default and only accessible on demand with a mandatory written justification (≥ 10 characters), permanently recorded in an immutable **Audit Log**.
- **Routing & Sites:**
  - **Multi-Country Public Holiday Manager:** Supports **204 countries** & regional subdivisions (configurable via `.env` `HOLIDAY_COUNTRIES`, powered by `feiertage-api.de` for Germany and `date.nager.at` worldwide), checks for duplicates in 3CX, stores each department's region, and creates/deletes holidays via the 3CX XAPI.
  - **Team-Lead Controls:** 1-click agent queue login/logout (`QueueStatus`) and department office-hours override (`Default`, `ForceOpened`, `ForceClosed`, `ForceBreak`, `ForceHoliday`) — every action logged in the Audit Log.
  - Searchable **DID / Inbound Rules documentation** & Ring Groups overview.
- **Wallboards:** Create/edit unlimited boards, assign queues, tune SLA thresholds, rotate read-only keys, test webhooks, and copy kiosk URLs.

---

## Quick Start

### Option 1: One-Line Linux Installer (Debian / Ubuntu + `systemd`)

```bash
curl -fsSL https://raw.githubusercontent.com/RayTrunk/switchboard/main/install.sh | sudo bash
```

Installs SwitchBoard into `/opt/switchboard`, walks you through `.env` setup (Live 3CX or Mock Mode), and enables `switchboard.service` for automatic startup on boot.

### Option 2: Docker Compose (Recommended for Servers / NAS / Portainer)

```bash
git clone https://github.com/RayTrunk/switchboard.git
cd switchboard
cp .env.example .env
# Edit .env (set THREECX_URL, THREECX_CLIENT_ID, THREECX_API_KEY, ADMIN_PASS, MOCK_MODE=false)
docker compose up -d --build
```

Or pull the pre-built multi-arch image (`linux/amd64`, `linux/arm64`) from GitHub Container Registry:

```yaml
services:
  switchboard:
    image: ghcr.io/raytrunk/switchboard:latest
    container_name: switchboard-3cx
    restart: unless-stopped
    ports:
      - "8080:8080"
    env_file:
      - .env
    volumes:
      - wallboard_data:/app/data

volumes:
  wallboard_data:
```

### Option 3: Local Development (Mock Mode — No 3CX Required)

```bash
cp .env.example .env
python3 -m venv .venv
source .venv/bin/activate   # Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8080
```

With `MOCK_MODE=true`, realistic live calls, queues, agents, and 7 days of historical data are generated automatically. The default kiosk URL is logged on startup; the Admin UI is at `http://localhost:8080/admin`.

---

## 3CX V20 API Setup

In the 3CX Management Console go to **Admin → Integrations → API → Add**:
1. Enable **3CX Configuration API (XAPI)** access (`client_credentials`).
2. Choose the **Department** (`System`) and **Role**:
   - **System Administrator:** Live wallboard, system status, trunks, services, SBCs, SIP devices, routing.
   - **System Owner:** Full feature set including 30-day call log reports, 3CX Audit Log, holiday sync, and team-lead controls.
3. Copy **Client ID** (`THREECX_CLIENT_ID`) and **API Key** (`THREECX_API_KEY`) into `.env`.

---

## Reverse Proxy (HTTPS + SSE)

Server-Sent Events require proxy buffering to be disabled.

**Caddy (`Caddyfile`):**
```caddy
wallboard.example.com {
    reverse_proxy 127.0.0.1:8080 {
        flush_interval -1
    }
}
```

**Nginx:**
```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_buffering off;
    proxy_cache off;
    chunked_transfer_encoding off;
}
```

---

## Configuration (`.env`)

| Variable | Description | Default |
|---|---|---|
| `THREECX_URL` | 3CX V20 base URL (no trailing `/`) | `https://pbx.example.com` |
| `THREECX_CLIENT_ID` | OAuth2 Client ID from 3CX API integration | — |
| `THREECX_API_KEY` | OAuth2 Client Secret / API Key | — |
| `ADMIN_USER` | Username for `/admin` (HTTP Basic Auth) | `admin` |
| `ADMIN_PASS` | Strong password for `/admin` | `admin` |
| `MOCK_MODE` | `true` for demo data, `false` for live 3CX | `true` |
| `DATABASE_PATH` | Path to SQLite database file | `./data/wallboard.db` |
| `FAST_POLL_INTERVAL_SEC` | Live polling interval (seconds) | `3` |
| `SLOW_POLL_INTERVAL_SEC` | System/stats polling interval (seconds) | `45` |
| `HEARTBEAT_INTERVAL_SEC` | SSE heartbeat interval (seconds) | `15` |
| `VERIFY_SSL` | Verify 3CX TLS certificate (`true`/`false`) | `true` |
| `HOLIDAY_COUNTRIES` | Comma-separated ISO-2 country codes for Holiday Manager | `DE,AT,CH,US,GB,...` |
| `DEFAULT_HOLIDAY_COUNTRY` | Default selected country in Holiday Manager | `DE` |
| `SYSTEM_ALERT_WEBHOOK_URL` | Optional 24/7 IT-Health webhook (SBC/Trunk/Service/Disk/Backup) | — |
| `BACKUP_MAX_AGE_HOURS` | Max allowed 3CX backup age before warning/alert | `48` |
| `SPAM_PROVIDER` | Optional phone spam check provider (`ipqs`, `phoneblock`, `tellows`) | — |
| `SPAM_API_KEY` | API key for the configured spam provider (7-day SQLite cache) | — |

---

## Backup & Updates

**Safe online SQLite backup (no downtime):**
```bash
sqlite3 /opt/switchboard/data/wallboard.db ".backup '/backup/wallboard-$(date +%F).db'"
```

**Update (`systemd` install):**
```bash
cd /opt/switchboard && sudo git pull --ff-only && sudo ./.venv/bin/pip install -q -r requirements.txt && sudo systemctl restart switchboard
```

**Update (Docker):**
```bash
docker compose pull && docker compose up -d
```

---

## License

[MIT](LICENSE) — Copyright (c) 2026 Rainer Trunk
