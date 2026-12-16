/* SwitchBoard lightweight DE/EN i18n engine (zero dependencies, lossless live switching) */
(() => {
  "use strict";

  const STORAGE_KEY = "sb_lang";

  // Exact German -> English UI dictionary (Login, Admin Center, Wallboard)
  const DE_TO_EN = {
    // Login
    "SwitchBoard — Anmeldung": "SwitchBoard — Sign In",
    "Melde dich mit deinem SwitchBoard-Zugang an.": "Sign in with your SwitchBoard account.",
    "Benutzername": "Username",
    "Passwort": "Password",
    "Anmelden": "Sign In",
    "Anmelden…": "Signing in…",
    "Bitte Benutzername und Passwort eingeben.": "Please enter username and password.",
    "Server nicht erreichbar. Bitte Verbindung prüfen.": "Server unreachable. Please check your connection.",
    "SwitchBoard Multi-Tenant · 3CX V20 Wallboard & Admin": "SwitchBoard Multi-Tenant · 3CX V20 Wallboard & Admin",

    // Topbar & Tabs
    "Anlagen-Status": "PBX Status",
    "Geräte & Sicherheit": "Devices & Security",
    "Auswertungen": "Reports",
    "Routing & Standorte": "Routing & Sites",
    "Telefonbuch": "Phonebook",
    "Wallboards": "Wallboards",
    "Einstellungen": "Settings",
    "Mandanten": "Tenants",
    "Abmelden": "Sign Out",
    "PBX: Lade…": "PBX: Loading…",
    "Modus: …": "Mode: …",
    "Latenz: —": "Latency: —",
    "Verbunden": "Connected",
    "Getrennt": "Disconnected",
    "Deaktiviert": "Disabled",
    "Aktiv": "Active",
    "Gesperrt": "Locked",
    "Online": "Online",
    "Offline": "Offline",
    "Läuft": "Running",
    "Gestoppt": "Stopped",
    "Registriert": "Registered",
    "Nicht registriert": "Not registered",

    // Status Tab
    "3CX Version": "3CX Version",
    "Lizenz: —": "License: —",
    "SIP-Trunks": "SIP Trunks",
    "Gespräche": "Calls",
    "Ressourcen": "Resources",
    "Aktive Gespräche": "Active Calls",
    "Verfügbare Agenten": "Available Agents",
    "SIP-Trunks (Amtsleitungen)": "SIP Trunks",
    "3CX Dienste": "3CX Services",
    "Letzte 3CX Backups": "Recent 3CX Backups",
    "System-Ereignisse (3CX Event Log)": "System Events (3CX Event Log)",
    "Aktualisieren": "Refresh",
    "Name": "Name",
    "Status": "Status",
    "Dienst": "Service",
    "Speicher": "Memory",
    "Datei": "File",
    "Größe": "Size",
    "Datum": "Date",
    "Zeitpunkt": "Timestamp",
    "Meldung": "Message",
    "Quelle": "Source",

    // Devices & Security Tab
    "SBCs (Filialen / Außenstellen)": "SBCs (Branches / Sites)",
    "IP-Telefone & SIP-Geräte": "IP Phones & SIP Devices",
    "Rufnummern-Sperrliste (Spam-Schutz)": "Blocked Numbers (Spam Protection)",
    "IP-Blocklist (3CX Firewall)": "IP Blocklist (3CX Firewall)",
    "3CX Audit-Log": "3CX Audit Log",
    "Spam-Check": "Spam Check",
    "Sperren": "Block",
    "Entsperren": "Unblock",
    "Entfernen": "Remove",
    "Suchen": "Search",
    "Zurücksetzen": "Reset",
    "Rufnummer": "Phone Number",
    "Beschreibung": "Description",
    "Aktionen": "Actions",
    "Aktion": "Action",
    "IP-Adresse": "IP Address",
    "Ablauf": "Expires",
    "Modell": "Model",
    "Firmware": "Firmware",
    "Nebenstelle": "Extension",
    "Standort": "Site",
    "Benutzer": "User",
    "Objekt": "Object",
    "Hohes Risiko": "High Risk",
    "Verdächtig": "Suspicious",
    "Unauffällig": "Clean",

    // Reports Tab
    "Heute": "Today",
    "7 Tage": "7 Days",
    "30 Tage": "30 Days",
    "Alle Queues": "All Queues",
    "Laden": "Load",
    "CSV-Export": "CSV Export",
    "Drucken / PDF": "Print / PDF",
    "Anrufe gesamt": "Total Calls",
    "Angenommen": "Answered",
    "Abgebrochen": "Abandoned",
    "Abbruchquote": "Abandon Rate",
    "Ø Wartezeit": "Avg Wait Time",
    "SLA-Erfüllung": "SLA Compliance",
    "Queue-Übersicht": "Queue Overview",
    "Tagesverlauf": "Daily Trend",
    "Peak-Heatmap (Wochentag × Stunde)": "Peak Heatmap (Weekday × Hour)",
    "Queue": "Queue",
    "Gesamt": "Total",
    "Max Wartezeit": "Max Wait",
    "SLA %": "SLA %",
    "Agenten-Auswertung (DSGVO-geschützt · Audit-pflichtig)": "Agent Report (GDPR-Protected · Audited)",
    "Protokollierter Zugriff": "Audited Access",
    "Begründet abrufen & protokollieren": "Request & Log Access",
    "Ausblenden": "Hide",
    "Automatische Berichte (Webhook-Zeitpläne)": "Automated Reports (Webhook Schedules)",
    "Täglich": "Daily",
    "Wöchentlich": "Weekly",
    "Zeitplan anlegen": "Create Schedule",
    "Jetzt senden": "Send Now",
    "Audit-Log (Protokollierte Zugriffe & Änderungen)": "Audit Log (Recorded Access & Changes)",
    "Erweiterte 3CX-Auswertungen": "Extended 3CX Reports",
    "Rückrufe": "Callbacks",
    "Ringgruppen": "Ring Groups",
    "Queue-Besetzung": "Queue Staffing",

    // Routing & Sites Tab
    "Abteilungen & Geschäftszeiten": "Departments & Office Hours",
    "Notruf-Standorte (EmergencyGeoLocations)": "Emergency Locations (EmergencyGeoLocations)",
    "Feiertags-Manager (Automatischer 3CX-Import)": "Holiday Manager (Automatic 3CX Import)",
    "Feiertage laden": "Load Holidays",
    "In 3CX anlegen": "Apply to 3CX",
    "Vorhandene 3CX-Feiertage": "Existing 3CX Holidays",
    "Teamleiter-Steuerung (Queue-Agenten)": "Team Lead Control (Queue Agents)",
    "Urlaubs- & Abwesenheits-Planer (Präsenzprofile)": "Vacation & Absence Planner (Presence Profiles)",
    "Eingehende Regeln (Inbound Rules)": "Inbound Rules",
    "Abteilung": "Department",
    "Modus": "Mode",
    "Bundesland": "Region / State",
    "Speichern": "Save",
    "Setzen": "Apply",
    "Einbuchen": "Log In",
    "Ausbuchen": "Log Out",
    "Eingeloggt": "Logged In",
    "Abgemeldet": "Logged Out",
    "Mitarbeiter": "Employee",
    "Profil": "Profile",
    "Queues": "Queues",
    "Land": "Country",
    "Jahr": "Year",
    "Ansage (optional)": "Prompt (optional)",

    // Phonebook Tab
    "Firmen-Telefonbuch (3CX Kontakte)": "Company Phonebook (3CX Contacts)",
    "Nachname A–Z": "Last Name A–Z",
    "Firma A–Z": "Company A–Z",
    "Neueste zuerst": "Newest First",
    "3CX-CSV Export": "3CX CSV Export",
    "Jetzt mit 3CX syncen": "Sync with 3CX Now",
    "Synchronisiere…": "Syncing…",
    "3CX-Polling & Cache (Verbindungs-Schonung)": "3CX Polling & Cache (Connection Saver)",
    "Smart-Idle aktiv": "Smart Idle Active",
    "Live-Takt (Sek.)": "Live Interval (sec)",
    "Health-Takt (Sek.)": "Health Interval (sec)",
    "Stammdaten-Cache (Sek.)": "Config Cache (sec)",
    "Telefonbuch-Sync (Min.)": "Phonebook Sync (min)",
    "Neuer Kontakt": "New Contact",
    "Kontakt bearbeiten": "Edit Contact",
    "Kontakt speichern": "Save Contact",
    "Abbrechen": "Cancel",
    "Bearbeiten": "Edit",
    "Löschen": "Delete",
    "Alle": "All",
    "Zurück": "Previous",
    "Weiter": "Next",
    "Vorname": "First Name",
    "Nachname": "Last Name",
    "Firma": "Company",
    "Geschäftlich": "Business",
    "Geschäftlich 2": "Business 2",
    "Mobil": "Mobile",
    "Mobil 2": "Mobile 2",
    "Privat": "Home",
    "Fax": "Fax",
    "E-Mail": "Email",
    "Tag": "Tag",
    "CSV-Import (3CX & Deutsch)": "CSV Import (3CX & German)",
    "Duplikate anhand Rufnummer überspringen": "Skip duplicates by phone number",
    "CSV importieren": "Import CSV",

    // Wallboards Tab
    "Konfigurierte Wallboards": "Configured Wallboards",
    "Neues Board": "New Board",
    "Board anlegen": "Create Board",
    "Board bearbeiten": "Edit Board",
    "Board speichern": "Save Board",
    "Kiosk öffnen": "Open Kiosk",
    "URL kopieren": "Copy URL",
    "Webhook testen": "Test Webhook",
    "Board-Name": "Board Name",
    "Slug (URL-Kurzname)": "Slug (URL Path)",
    "Zugeordnete Queues": "Assigned Queues",
    "Wartezeit Warnung (s)": "Wait Warning (s)",
    "Wartezeit Kritisch (s)": "Wait Critical (s)",
    "Warteschlange Warnung": "Queue Length Warning",
    "Warteschlange Kritisch": "Queue Length Critical",
    "SLA-Ziel (s)": "SLA Target (s)",
    "Webhook-Cooldown (s)": "Webhook Cooldown (s)",
    "Alert-Webhook-URL (optional)": "Alert Webhook URL (optional)",
    "Neuen Read-Only-Key generieren (alter Link wird ungültig)": "Regenerate Read-Only Key (invalidates old link)",

    // Settings Tab
    "3CX V20 Verbindung": "3CX V20 Connection",
    "3CX Basis-URL": "3CX Base URL",
    "3CX Client-ID": "3CX Client ID",
    "3CX API-Schlüssel": "3CX API Key",
    "Mock-Modus (Demo-Daten ohne Live-3CX)": "Mock Mode (Demo data without live 3CX)",
    "SSL-Zertifikat prüfen (VERIFY_SSL)": "Verify SSL Certificate (VERIFY_SSL)",
    "3CX Verbindung testen": "Test 3CX Connection",
    "Spam-Schutz (Rufnummern-Reputation)": "Spam Protection (Caller Reputation)",
    "Spam-Provider": "Spam Provider",
    "Deaktiviert (kein externer Anbieter)": "Disabled (no external provider)",
    "Standard-Ländercode": "Default Country Code",
    "Cache-Dauer (Tage)": "Cache Duration (Days)",
    "24/7 IT-Health Webhook": "24/7 IT-Health Webhook",
    "Health-Webhook testen": "Test Health Webhook",
    "Feiertags-Länder & Sprache": "Holiday Countries & Language",
    "Aktive Länder (ISO-2, kommagetrennt)": "Active Countries (ISO-2, comma-separated)",
    "Standard-Land": "Default Country",
    "Oberflächen-Sprache (Mandanten-Standard)": "Interface Language (Tenant Default)",
    "Automatisch (Browser-Sprache)": "Automatic (Browser Language)",
    "Deutsch (DE)": "German (DE)",
    "English (EN)": "English (EN)",
    "Admin-Zugangsdaten": "Admin Credentials",
    "Admin-Benutzername": "Admin Username",
    "Neues Admin-Passwort": "New Admin Password",
    "Einstellungen verschlüsselt speichern": "Save Encrypted Settings",
    "Benutzerverwaltung (Mandant)": "User Management (Tenant)",
    "Admin & Teamleiter": "Admin & Team Lead",
    "Anzeigename": "Display Name",
    "Rolle": "Role",
    "Letzter Login": "Last Login",
    "Passwort (mind. 6 Zeichen)": "Password (min. 6 chars)",
    "Teamleiter (Betrieb & Auswertungen)": "Team Lead (Operations & Reports)",
    "Mandanten-Admin (inkl. Einstellungen & Benutzer)": "Tenant Admin (incl. Settings & Users)",
    "Super-Admin (alle Mandanten)": "Super Admin (all tenants)",
    "Benutzer anlegen": "Create User",
    "Aktuelle Sitzung": "Current Session",

    // Tenants Tab
    "Mandanten-Übersicht (Multi-Tenant)": "Tenant Overview (Multi-Tenant)",
    "Mandant": "Tenant",
    "Slug": "Slug",
    "3CX-Status": "3CX Status",
    "Boards / SSE": "Boards / SSE",
    "Öffnen": "Open",
    "Aktivieren": "Activate",
    "Deaktivieren": "Deactivate",
    "Neuen Mandanten anlegen": "Create New Tenant",
    "Eigene SQLite-DB & 3CX-Collector": "Isolated SQLite DB & 3CX Collector",
    "Firmen- / Mandantenname": "Company / Tenant Name",
    "Mandanten-Slug (URL-Kurzname)": "Tenant Slug (URL Path)",
    "3CX V20 URL (optional)": "3CX V20 URL (optional)",
    "3CX Client-ID (optional)": "3CX Client ID (optional)",
    "3CX API-Schlüssel (optional, wird verschlüsselt)": "3CX API Key (optional, encrypted)",
    "Zuerst im Mock-Modus starten": "Start in Mock Mode first",
    "Initialer Mandanten-Admin (optional)": "Initial Tenant Admin (optional)",
    "Initiales Admin-Passwort (mind. 6 Zeichen)": "Initial Admin Password (min. 6 chars)",
    "Mandant anlegen & starten": "Create & Start Tenant",

    // Dialogs
    "Bestätigung": "Confirmation",
    "Bitte bestätigen": "Please Confirm",
    "Bestätigen": "Confirm",
    "Hinweis": "Notice",
    "Schließen": "Close",
    "Kopieren": "Copy",
    "Endgültig löschen": "Delete Permanently",

    // Wallboard Kiosk View
    "Wartende Anrufe": "Waiting Calls",
    "Längste Wartezeit": "Longest Wait",
    "Aktive Gespräche": "Active Calls",
    "Verfügbare Agenten": "Available Agents",
    "Abbruchquote heute": "Abandon Rate Today",
    "SLA heute": "SLA Today",
    "Warteschlangen": "Queues",
    "Agenten": "Agents",
    "Tagesverlauf (stündlich)": "Hourly Trend",
    "Verfügbar": "Available",
    "Im Gespräch": "Talking",
    "Abwesend": "Away",
    "Pause": "Break",
    "Verbindung zum Server unterbrochen – Verbinde neu…": "Connection to server lost – Reconnecting…",
    "3CX PBX getrennt – zeige letzte bekannte Daten": "3CX PBX disconnected – showing last known data",
    "DEMO / MOCK": "DEMO / MOCK",
  };

  const PREFIX_RULES = [
    [/^PBX: Verbunden(.*)$/, "PBX: Connected$1"],
    [/^PBX: Getrennt(.*)$/, "PBX: Disconnected$1"],
    [/^PBX: Lade…$/, "PBX: Loading…"],
    [/^Modus: (.*)$/, "Mode: $1"],
    [/^Latenz: (.*)$/, "Latency: $1"],
    [/^Lizenz: (.*)$/, "License: $1"],
    [/^Mandant: (.*)$/, "Tenant: $1"],
    [/^(\d+) Mandant\(en\)$/, "$1 Tenant(s)"],
    [/^(\d+) Mandanten$/, "$1 Tenants"],
    [/^Nächster Verbindungsversuch in (\d+) Sekunden…$/, "Next reconnect attempt in $1 seconds…"],
    [/^Stand: (.*)$/, "Updated: $1"],
  ];

  function detectBrowserLang() {
    const nav = (navigator.language || "de").toLowerCase();
    return nav.startsWith("de") ? "de" : "en";
  }

  function resolveInitialLang() {
    const urlLang = new URLSearchParams(window.location.search).get("lang");
    if (urlLang === "de" || urlLang === "en") return urlLang;
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      if (saved === "de" || saved === "en") return saved;
    } catch (_) {}
    return "de";
  }

  let currentLang = resolveInitialLang();
  let observer = null;
  let applying = false;

  function translateText(deText, lang = currentLang) {
    if (lang === "de" || !deText) return deText;
    const trimmed = deText.trim();
    if (!trimmed) return deText;
    let out = DE_TO_EN[trimmed];
    if (!out) {
      for (const [re, repl] of PREFIX_RULES) {
        if (re.test(trimmed)) {
          out = trimmed.replace(re, repl);
          break;
        }
      }
    }
    if (!out) return deText;
    // Preserve leading/trailing whitespace
    const lead = deText.match(/^\s*/)[0];
    const trail = deText.match(/\s*$/)[0];
    return `${lead}${out}${trail}`;
  }

  function translateElementTree(root) {
    if (!root) return;
    applying = true;
    try {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
        acceptNode(node) {
          const p = node.parentElement;
          if (!p) return NodeFilter.FILTER_REJECT;
          const tag = p.tagName;
          if (tag === "SCRIPT" || tag === "STYLE" || tag === "CODE" || tag === "TEXTAREA") {
            return NodeFilter.FILTER_REJECT;
          }
          if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
          return NodeFilter.FILTER_ACCEPT;
        },
      });

      const nodes = [];
      let cur;
      while ((cur = walker.nextNode())) nodes.push(cur);

      for (const n of nodes) {
        if (n.__sbOrig === undefined) {
          n.__sbOrig = n.nodeValue;
        }
        const target = currentLang === "de" ? n.__sbOrig : translateText(n.__sbOrig, currentLang);
        if (n.nodeValue !== target) {
          n.nodeValue = target;
        }
      }

      if (root.querySelectorAll) {
        root.querySelectorAll("[placeholder], [title], [aria-label]").forEach((el) => {
          for (const attr of ["placeholder", "title", "aria-label"]) {
            if (!el.hasAttribute(attr)) continue;
            const origKey = `sbOrig_${attr}`;
            if (el.dataset[origKey] === undefined) {
              el.dataset[origKey] = el.getAttribute(attr) || "";
            }
            const orig = el.dataset[origKey];
            const val = currentLang === "de" ? orig : translateText(orig, currentLang);
            if (el.getAttribute(attr) !== val) el.setAttribute(attr, val);
          }
        });
      }

      if (root === document.body || root === document) {
        if (!document.documentElement.dataset.sbOrigTitle) {
          document.documentElement.dataset.sbOrigTitle = document.title;
        }
        document.title =
          currentLang === "de"
            ? document.documentElement.dataset.sbOrigTitle
            : translateText(document.documentElement.dataset.sbOrigTitle, currentLang);
        document.documentElement.lang = currentLang;
      }
    } finally {
      applying = false;
    }
  }

  function syncSwitchers() {
    document.querySelectorAll("[data-lang-switcher]").forEach((sel) => {
      if (sel.tagName === "SELECT") {
        sel.value = currentLang;
      } else {
        sel.textContent = currentLang.toUpperCase();
      }
    });
  }

  function setLang(lang, { persist = true } = {}) {
    const resolved = lang === "auto" ? detectBrowserLang() : lang === "en" ? "en" : "de";
    currentLang = resolved;
    if (persist) {
      try {
        if (lang === "auto") localStorage.removeItem(STORAGE_KEY);
        else localStorage.setItem(STORAGE_KEY, resolved);
      } catch (_) {}
    }
    syncSwitchers();
    translateElementTree(document.body);
    window.dispatchEvent(new CustomEvent("sb:langchange", { detail: { lang: currentLang } }));
  }

  function applyTenantDefault(pref) {
    // Only override if the user has not explicitly picked a manual language in localStorage
    let hasManual = false;
    try {
      hasManual = Boolean(localStorage.getItem(STORAGE_KEY));
    } catch (_) {}
    if (!hasManual && pref) {
      setLang(pref, { persist: false });
    }
  }

  function init() {
    syncSwitchers();
    translateElementTree(document.body);

    document.querySelectorAll("[data-lang-switcher]").forEach((el) => {
      if (el.tagName === "SELECT") {
        el.addEventListener("change", () => setLang(el.value, { persist: true }));
      } else {
        el.addEventListener("click", () => setLang(currentLang === "de" ? "en" : "de", { persist: true }));
      }
    });

    observer = new MutationObserver((mutations) => {
      if (applying || currentLang === "de") return;
      for (const m of mutations) {
        for (const node of m.addedNodes) {
          if (node.nodeType === Node.ELEMENT_NODE) {
            translateElementTree(node);
          } else if (node.nodeType === Node.TEXT_NODE && node.parentElement) {
            translateElementTree(node.parentElement);
          }
        }
      }
    });
    observer.observe(document.body, { childList: true, subtree: true });
  }

  window.sbI18n = {
    getLang: () => currentLang,
    setLang,
    applyTenantDefault,
    t: (deText) => translateText(deText, currentLang),
    apply: (root) => translateElementTree(root || document.body),
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
