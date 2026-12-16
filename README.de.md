# SwitchBoard

**Open-Source 24/7 Wallboard & Admin Command Center für 3CX V20** von Rainer Trunk — leichtgewichtig, selbstgehostet und DSGVO-fokussiert.

[English](README.md) · [Deutsch](README.de.md)

Entwickelt mit **Python 3.12+ / FastAPI**, **SQLite (WAL)** und reinem **HTML5 / CSS / Vanilla JS** (Single-Artifact ohne Node.js/Webpack-Build, gestaltet nach Apple Human Interface Guidelines mit Liquid Glass auf der Funktions-Ebene).

> **Hinweis:** Inoffizielles Open-Source-Community-Projekt — nicht mit 3CX Ltd. verbunden oder von 3CX offiziell unterstützt. Alle Markennamen gehören ihren jeweiligen Eigentümern.

---

## Screenshots

### 24/7 Kiosk-Wallboard (16:9 Dark Mode)
![SwitchBoard 16:9 Kiosk-Wallboard](docs/screenshots/wallboard-kiosk.png)

### Admin Command Center — Anlagen-Status & SIP-Trunks
![SwitchBoard Admin Anlagen-Status](docs/screenshots/admin-status.png)

### Langzeit-Auswertungen — Peak-Heatmap & Tagesverlauf
![SwitchBoard Auswertungen und Peak-Heatmap](docs/screenshots/admin-reports.png)

---

## Funktionsumfang

### 1. 24/7 Kiosk-Wallboard (`/board/{slug}?key={read_only_token}`)
- **16:9 Dark Mode ohne Scrollbalken** für 1080p- und 4K-TV-Displays mit klarer Tabular-Numbers-Typografie.
- **Live-KPIs:** Wartende Anrufe, längste Wartezeit, aktive Gespräche, verfügbare Agenten, Abbruchquote heute, SLA-Erfüllung (%).
- **Warteschlangen-Tabelle, Live-Agenten-Grid & stündliches SVG-Verlaufsdiagramm.**
- **Visuelle & Webhook-Alarme:** Konfigurierbare Warning-/Critical-Schwellenwerte mit pulsierendem Critical-Rahmen + optionalem MS-Teams-/JSON-Webhook mit Cooldown.
- **24/7-Resilienz:** Server-Sent Events (SSE) mit SHA-256-Diff-Push, 15s-UTC-Heartbeat, >30s-Disconnect-Overlay und automatischem Exponential-Backoff-Reconnect (2s, 5s, 10s, 30s).

### 2. Multi-Tenant Admin Command Center (`/login` & `/admin`)
- **Mandantenfähigkeit & Rollen (SWITCHBOARD-MM BETA):** Verwalte mehrere vollständig getrennte 3CX-V20-Anlagen in einer SwitchBoard-Instanz — jeder Mandant erhält eine eigene SQLite-Datenbank (`data/tenants/<slug>.db`), einen eigenen 3CX-Collector, verschlüsselte Settings und eigene Kiosk-URLs (`/t/{mandant}/board/{slug}?key=...`; `/board/{slug}?key=...` bleibt für `default` 100 % abwärtskompatibel).
- **Eigene Login-Seite & Rollen (RBAC):** Liquid-Glass-Anmeldeseite (`/login`, `HttpOnly`-Session-Cookies) mit **Super-Admin** (Mandanten-Switcher & -Verwaltung), **Mandanten-Admin** (Einstellungen & Benutzerverwaltung) und **Teamleiter** (Betrieb, Auswertungen, Routing & Telefonbuch ohne Einstellungszugriff).
- **Zweisprachige Oberfläche (DE / EN):** Sofort-Umschalter in Topbar, Login & Wallboard (`?lang=en`) sowie Mandanten-Standardsprache in den Einstellungen.
- **3CX-Verbindungs-Schonung & lokaler Telefonbuch-Cache:** 3-Stufen-Polling (Live / Health / 10-Min.-Stammdaten-Cache), Smart-Idle-Drosselung (30 s im Leerlauf), 403/429-Backoff sowie ein lokaler SQLite-**3CX-Telefonbuch-Cache** mit einstellbarem Sync-Intervall (Standard: 2 Std.), Sofort-Sync-Button, Write-Through-Editor, A–Z-Filter, Sortierung und offiziellem 3CX-V20-CSV-Export/-Import.
- **Sicherheits-Härtung:** CSRF-Schutz, strikte CSP & `X-Frame-Options: DENY`, SSRF-URL-Prüfung, PBKDF2-SHA256-Passwörter, Fernet-Verschlüsselung at rest, CSV-Formel-Schutz und Login-Rate-Limiting.
- **Anlagen-Status:** 3CX-Version, Lizenz- & Wartungsablauf, parallele Gespräche vs. Limit, registrierte Nebenstellen, SIP-Trunks (Online/Offline), 3CX-Dienste (Status & RAM), **3CX-Backup-Überwachung**, aktive Gespräche live, aktuelle EventLogs, API-Latenz & optionaler **24/7 IT-Health-Webhook** (Alarm bei SBC-/Trunk-/Dienst-Ausfall, Festplatte ≥ 85 % oder veraltetem Backup).
- **Geräte & Sicherheit:** Status aller **SBCs** (Filialen/Außenstellen), durchsuchbare **IP-Telefone / SIP-Geräte** (Hersteller, Modell, MAC, IP, Firmware-Update-Hinweis), **durchsuchbare IP-Blocklist mit 1-Klick-Entsperrung**, **Spam-Rufnummern sperren & entfernen** sowie **3CX Admin-Audit-Log** *(Geräte-, SBC- & Backup-Tokens werden im Backend strikt ausgefiltert)*.
- **Langzeit-Auswertungen (DSGVO- & Betriebsrats-konform):**
  - Automatischer tagesweiser 30-Tage-Sync aus 3CX `ReportCallLogData` lokal in SQLite (Anrufer-Rufnummern werden niemals gespeichert).
  - Zeitraum- & Queue-Filter, Trend-Delta zur Vorperiode, **Peak-Heatmap** (Mo–So × 07–20 Uhr), Tagesverlauf, Excel-DE-kompatibler **CSV-Export** (UTF-8 BOM / `;`), **PDF-Druckansicht**, erweiterte 3CX-Berichte (Rufgruppen, Rückrufe, SLA-Verstöße) und automatische **Webhook-Berichtszeitpläne**.
  - **Audit-geschützte Agenten-Auswertung:** Personenbezogene Kennzahlen sind standardmäßig ausgeblendet und nur auf ausdrückliches Verlangen mit schriftlicher Pflicht-Begründung (≥ 10 Zeichen) abrufbar — jeder Zugriff wird dauerhaft im unveränderlichen **Audit-Log** protokolliert.
- **Routing & Standorte:**
  - **Internationaler Feiertags-Manager:** Unterstützt **204 Länder** inkl. Bundesländer/Kantone/States (per `.env` `HOLIDAY_COUNTRIES` konfigurierbar via `feiertage-api.de` & `date.nager.at`), prüft auf Duplikate in 3CX, speichert die Region je Abteilung und legt/löscht Feiertage direkt per 3CX XAPI.
  - **Teamleiter-Steuerung:** Queue-Agenten per Klick ein-/ausbuchen (`QueueStatus`) und Geschäftszeiten-Override (`Default`, `ForceOpened`, `ForceClosed`, `ForceBreak`, `ForceHoliday`) je Standort — jede Änderung wird im Audit-Log protokolliert.
  - Durchsuchbare **DID-/Inbound-Routing-Dokumentation** & Rufgruppen-Übersicht.
- **Wallboards:** Beliebig viele Boards verwalten, Queues zuordnen, SLA-Grenzwerte definieren, Read-Only-Keys rotieren, Webhooks testen & Kiosk-URL kopieren.

---

## Schnellstart

### Option 1: Linux One-Liner (Debian / Ubuntu + `systemd`)

```bash
curl -fsSL https://raw.githubusercontent.com/RayTrunk/switchboard/main/install.sh | sudo bash
```

Installiert SwitchBoard unter `/opt/switchboard`, fragt `.env` interaktiv ab (Live-3CX oder Mock-Modus) und richtet `switchboard.service` als automatischen Autostart-Dienst ein.

### Option 2: Docker Compose (Empfohlen für Server / NAS / Portainer)

```bash
git clone https://github.com/RayTrunk/switchboard.git
cd switchboard
cp .env.example .env
# .env anpassen (THREECX_URL, THREECX_CLIENT_ID, THREECX_API_KEY, ADMIN_PASS, MOCK_MODE=false)
docker compose up -d --build
```

Alternativ direkt das fertige Multi-Arch-Image (`linux/amd64`, `linux/arm64`) aus der GitHub Container Registry nutzen:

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

### Option 3: Lokaler Test im Mock-Modus (ohne 3CX)

```bash
cp .env.example .env
python3 -m venv .venv
source .venv/bin/activate   # Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8080
```

Mit `MOCK_MODE=true` erzeugt SwitchBoard sofort realistische Live-Daten und 7 Tage Auswertungshistorie. Die Kiosk-URL des Default-Boards `main` wird beim Start im Terminal geloggt; der Admin-Bereich liegt unter `http://localhost:8080/admin`.

---

## 3CX V20 API einrichten

In der 3CX-Verwaltungskonsole unter **Admin → Integrationen → API → Hinzufügen**:
1. **3CX-Konfigurations-API (XAPI)** aktivieren (`client_credentials`).
2. **Abteilung** (`System`) und **Rolle** wählen:
   - **Systemadministrator:** Live-Wallboard, Anlagen-Status, Trunks, Dienste, SBCs, SIP-Geräte, Routing.
   - **Systemeigentümer:** Voller Funktionsumfang inkl. 30-Tage-CallLog-Auswertung, 3CX-Audit-Log, Feiertags-Sync & Teamleiter-Steuerung.
3. **Client-ID** (`THREECX_CLIENT_ID`) und **API-Schlüssel** (`THREECX_API_KEY`) in `.env` eintragen.

---

## Reverse Proxy (HTTPS + SSE)

Für Server-Sent Events muss das Proxy-Buffering deaktiviert sein.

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

## Konfiguration (`.env`)

| Variable | Beschreibung | Standard |
|---|---|---|
| `THREECX_URL` | Basis-URL der 3CX V20 (ohne abschließenden `/`) | `https://pbx.example.com` |
| `THREECX_CLIENT_ID` | OAuth2 Client ID aus der 3CX API-Integration | — |
| `THREECX_API_KEY` | OAuth2 Client Secret / API-Key | — |
| `ADMIN_USER` | Benutzername für `/admin` (HTTP Basic Auth) | `admin` |
| `ADMIN_PASS` | Starkes Passwort für `/admin` | `admin` |
| `MOCK_MODE` | `true` für Testdaten, `false` für Live-3CX | `true` |
| `DATABASE_PATH` | Pfad zur SQLite-Datenbank | `./data/wallboard.db` |
| `FAST_POLL_INTERVAL_SEC` | Live-Polling-Intervall (Sekunden) | `3` |
| `SLOW_POLL_INTERVAL_SEC` | System-/Statistik-Intervall (Sekunden) | `45` |
| `HEARTBEAT_INTERVAL_SEC` | SSE-Heartbeat-Intervall (Sekunden) | `15` |
| `VERIFY_SSL` | 3CX-SSL-Zertifikat prüfen (`true`/`false`) | `true` |
| `HOLIDAY_COUNTRIES` | Aktivierte Länder im Feiertags-Manager (ISO-2 kommagetrennt) | `DE,AT,CH,US,GB,...` |
| `DEFAULT_HOLIDAY_COUNTRY` | Standard-Land im Feiertags-Manager | `DE` |
| `SYSTEM_ALERT_WEBHOOK_URL` | Optionaler 24/7 IT-Health-Webhook (SBC/Trunk/Dienst/Disk/Backup) | — |
| `BACKUP_MAX_AGE_HOURS` | Max. zulässiges 3CX-Backup-Alter vor Warnung/Alarm | `48` |
| `SPAM_PROVIDER` | Optionaler Spam-Check-Provider (`ipqs`, `phoneblock`, `tellows`) | — |
| `SPAM_API_KEY` | API-Key für den Spam-Provider (inkl. 7-Tage-SQLite-Cache) | — |

---

## Backup & Updates

**Sauberes Online-Backup der SQLite-DB (im laufenden Betrieb):**
```bash
sqlite3 /opt/switchboard/data/wallboard.db ".backup '/backup/wallboard-$(date +%F).db'"
```

**Update (`systemd`-Installation):**
```bash
cd /opt/switchboard && sudo git pull --ff-only && sudo ./.venv/bin/pip install -q -r requirements.txt && sudo systemctl restart switchboard
```

**Update (Docker):**
```bash
docker compose pull && docker compose up -d
```

---

## Lizenz

[MIT](LICENSE) — Copyright (c) 2026 Rainer Trunk
