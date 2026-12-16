(() => {
  "use strict";

  let boards = [];
  let discoveredQueues = [];

  const elBoardsList = document.getElementById("boards-list");
  const elQueueChips = document.getElementById("queue-chips");
  const elForm = document.getElementById("board-form");
  const elEditorTitle = document.getElementById("editor-title");
  const elEditingSlug = document.getElementById("editing-slug");
  const elRegenRow = document.getElementById("regen-token-row");
  const elFeedback = document.getElementById("form-feedback");
  const elToast = document.getElementById("toast");

  const fName = document.getElementById("f-name");
  const fSlug = document.getElementById("f-slug");
  const fQueuesManual = document.getElementById("f-queues-manual");
  const fWaitWarn = document.getElementById("f-wait-warn");
  const fWaitCrit = document.getElementById("f-wait-crit");
  const fQlenWarn = document.getElementById("f-qlen-warn");
  const fQlenCrit = document.getElementById("f-qlen-crit");
  const fSlaTarget = document.getElementById("f-sla-target");
  const fWebhookUrl = document.getElementById("f-webhook-url");
  const fWebhookCooldown = document.getElementById("f-webhook-cooldown");
  const fRegenToken = document.getElementById("f-regen-token");

  let currentAuth = { user: null, tenant: { id: 1, slug: "default", name: "Standard-Mandant" }, tenants: [] };

  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      document.querySelectorAll(".tab-btn").forEach((b) => {
        const active = b.dataset.tab === target;
        b.classList.toggle("active", active);
        b.setAttribute("aria-selected", String(active));
      });
      document.getElementById("tab-status").classList.toggle("hidden", target !== "status");
      document.getElementById("tab-devices").classList.toggle("hidden", target !== "devices");
      document.getElementById("tab-reports").classList.toggle("hidden", target !== "reports");
      document.getElementById("tab-routing").classList.toggle("hidden", target !== "routing");
      document.getElementById("tab-contacts").classList.toggle("hidden", target !== "contacts");
      document.getElementById("tab-boards").classList.toggle("hidden", target !== "boards");
      document.getElementById("tab-settings").classList.toggle("hidden", target !== "settings");
      const elTabTenants = document.getElementById("tab-tenants");
      if (elTabTenants) elTabTenants.classList.toggle("hidden", target !== "tenants");
      if (target === "devices") loadDevicesSecurity();
      if (target === "contacts") loadContacts(0);
      if (target === "settings") {
        loadAppSettings();
        loadUsers();
      }
      if (target === "tenants") loadTenants();
      if (target === "routing") {
        loadHolidayConfig();
        loadRoutingSites();
        loadControlAgents();
        loadAbsenceUsers();
      }
      if (target === "reports") {
        loadReports();
        loadExtendedReports();
        loadAuditLog();
        loadSchedules();
      }
    });
  });

  function showToast(msg, isError = false) {
    elToast.textContent = msg;
    elToast.classList.toggle("toast-error", Boolean(isError));
    elToast.classList.remove("hidden");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => elToast.classList.add("hidden"), isError ? 3800 : 2800);
  }

  // ------------------------------------------------------------------
  // In-App Liquid Glass Dialogs (replaces browser alert/confirm/prompt)
  // ------------------------------------------------------------------
  const elDlgBackdrop = document.getElementById("app-dialog-backdrop");
  const elDlgTitle = document.getElementById("app-dialog-title");
  const elDlgBadge = document.getElementById("app-dialog-badge");
  const elDlgBody = document.getElementById("app-dialog-body");
  const elDlgCopyWrap = document.getElementById("app-dialog-copy-wrap");
  const elDlgCopyInput = document.getElementById("app-dialog-copy-input");
  const elDlgCopyBtn = document.getElementById("app-dialog-copy-btn");
  const elDlgCancel = document.getElementById("app-dialog-cancel");
  const elDlgOk = document.getElementById("app-dialog-ok");

  function openAppDialog({
    title = "Bestätigung",
    message = "",
    badge = "",
    confirmText = "Bestätigen",
    cancelText = "Abbrechen",
    showCancel = true,
    danger = false,
    copyValue = null,
  }) {
    return new Promise((resolve) => {
      elDlgTitle.textContent = title;
      elDlgBody.textContent = message;
      elDlgBody.classList.toggle("hidden", !message);

      if (badge) {
        elDlgBadge.textContent = badge;
        elDlgBadge.classList.remove("hidden");
      } else {
        elDlgBadge.classList.add("hidden");
      }

      const hasCopy = copyValue !== null && copyValue !== undefined;
      elDlgCopyWrap.classList.toggle("hidden", !hasCopy);
      if (hasCopy) {
        elDlgCopyInput.value = String(copyValue);
      }

      elDlgCancel.textContent = cancelText;
      elDlgCancel.classList.toggle("hidden", !showCancel);
      elDlgOk.textContent = confirmText;
      elDlgOk.className = danger ? "btn btn-danger" : "btn btn-primary";

      elDlgBackdrop.classList.remove("hidden");

      const cleanup = (result) => {
        elDlgBackdrop.classList.add("hidden");
        elDlgOk.removeEventListener("click", onOk);
        elDlgCancel.removeEventListener("click", onCancel);
        elDlgBackdrop.removeEventListener("click", onBackdrop);
        elDlgCopyBtn.removeEventListener("click", onCopy);
        document.removeEventListener("keydown", onKey);
        resolve(result);
      };

      const onOk = () => cleanup(true);
      const onCancel = () => cleanup(false);
      const onBackdrop = (ev) => {
        if (ev.target === elDlgBackdrop) cleanup(showCancel ? false : true);
      };
      const onCopy = async () => {
        try {
          await navigator.clipboard.writeText(elDlgCopyInput.value);
          showToast("In Zwischenablage kopiert.");
        } catch (_) {
          elDlgCopyInput.focus();
          elDlgCopyInput.select();
          document.execCommand("copy");
          showToast("Text markiert — mit Strg+C kopieren.");
        }
      };
      const onKey = (ev) => {
        if (ev.key === "Escape") {
          ev.preventDefault();
          cleanup(showCancel ? false : true);
        } else if (ev.key === "Enter" && document.activeElement !== elDlgCancel) {
          ev.preventDefault();
          cleanup(true);
        }
      };

      elDlgOk.addEventListener("click", onOk);
      elDlgCancel.addEventListener("click", onCancel);
      elDlgBackdrop.addEventListener("click", onBackdrop);
      elDlgCopyBtn.addEventListener("click", onCopy);
      document.addEventListener("keydown", onKey);

      requestAnimationFrame(() => {
        if (hasCopy) {
          elDlgCopyInput.focus();
          elDlgCopyInput.select();
        } else if (danger && showCancel) {
          elDlgCancel.focus();
        } else {
          elDlgOk.focus();
        }
      });
    });
  }

  function uiConfirm(message, opts = {}) {
    return openAppDialog({
      title: opts.title || "Bitte bestätigen",
      message,
      badge: opts.badge || "",
      confirmText: opts.confirmText || (opts.danger ? "Löschen" : "Bestätigen"),
      cancelText: opts.cancelText || "Abbrechen",
      showCancel: true,
      danger: Boolean(opts.danger),
    });
  }

  function uiAlert(message, opts = {}) {
    return openAppDialog({
      title: opts.title || "Hinweis",
      message,
      badge: opts.badge || "Info",
      confirmText: opts.buttonText || "OK",
      showCancel: false,
      danger: false,
    });
  }

  function uiCopyDialog(value, opts = {}) {
    return openAppDialog({
      title: opts.title || "Kopieren",
      message: opts.message || "Bitte den folgenden Wert kopieren:",
      confirmText: "Schließen",
      showCancel: false,
      copyValue: value,
    });
  }

  // Custom in-app form validation (replaces native browser validation tooltips)
  function validateForm(form) {
    form.querySelectorAll(".field-invalid").forEach((el) => el.classList.remove("field-invalid"));
    for (const el of Array.from(form.elements)) {
      if (!el || el.disabled || typeof el.checkValidity !== "function") continue;
      if (el.checkValidity()) continue;

      const labelEl = el.id ? form.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null;
      const fieldName = (labelEl ? labelEl.textContent : el.placeholder || el.name || "Feld")
        .replace(/[:*]/g, "")
        .trim();

      let msg = `Bitte „${fieldName}“ korrekt ausfüllen.`;
      if (el.validity.valueMissing) {
        msg = `Bitte „${fieldName}“ ausfüllen.`;
      } else if (el.validity.tooShort) {
        msg = `„${fieldName}“ muss mindestens ${el.minLength} Zeichen lang sein.`;
      } else if (el.validity.typeMismatch && el.type === "url") {
        msg = `Bitte eine gültige URL (z. B. https://...) bei „${fieldName}“ eingeben.`;
      } else if (el.validity.typeMismatch && el.type === "email") {
        msg = `Bitte eine gültige E-Mail-Adresse bei „${fieldName}“ eingeben.`;
      } else if (el.validity.patternMismatch) {
        msg = `Ungültiges Format bei „${fieldName}“ (nur Kleinbuchstaben, Ziffern und Bindestrich).`;
      } else if (el.validity.rangeUnderflow) {
        msg = `„${fieldName}“ muss mindestens ${el.min} sein.`;
      } else if (el.validity.rangeOverflow) {
        msg = `„${fieldName}“ darf höchstens ${el.max} sein.`;
      }

      el.classList.add("field-invalid");
      el.focus();
      el.addEventListener("input", () => el.classList.remove("field-invalid"), { once: true });
      showToast(msg, true);
      return false;
    }
    return true;
  }

  function escapeHtml(str) {
    return String(str)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function buildKioskUrl(board) {
    const tSlug = currentAuth.tenant && currentAuth.tenant.slug ? currentAuth.tenant.slug : "default";
    const prefix = tSlug !== "default" ? `/t/${encodeURIComponent(tSlug)}` : "";
    return `${window.location.origin}${prefix}/board/${encodeURIComponent(board.slug)}?key=${encodeURIComponent(board.read_only_token)}`;
  }

  async function apiJson(url, options = {}) {
    const res = await fetch(url, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        "X-Requested-With": "SwitchBoard",
        ...(options.headers || {}),
      },
    });
    if (res.status === 401) {
      window.location.href = "/login";
      throw new Error("Sitzung abgelaufen — bitte neu anmelden.");
    }
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const body = await res.json();
        if (body.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
      } catch (_) {}
      throw new Error(detail);
    }
    if (res.status === 204) return null;
    return res.json();
  }

  // ------------------------------------------------------------------
  // Tab 1: Anlagen-Status
  // ------------------------------------------------------------------
  async function loadPbxStatus() {
    try {
      const data = await apiJson("/api/admin/pbx-status");

      // Header pills
      const pillPbx = document.getElementById("pill-pbx");
      const pillMode = document.getElementById("pill-mode");
      const pillClients = document.getElementById("pill-clients");
      const pillLatency = document.getElementById("pill-latency");

      pillPbx.textContent = data.pbx_connected ? "PBX: Verbunden" : "PBX: Getrennt";
      pillPbx.className = `pill ${data.pbx_connected ? "ok" : "crit"}`;

      pillMode.textContent = data.mock_mode ? "Modus: MOCK" : "Modus: LIVE 3CX";
      pillMode.className = `pill ${data.mock_mode ? "warn" : "ok"}`;

      pillClients.textContent = `SSE: ${data.sse_clients}`;
      pillLatency.textContent = `Latenz: ${data.fast_poll_latency_ms} ms`;

      // System KPIs
      const sys = data.system || {};
      document.getElementById("sys-version").textContent = sys.version || "—";
      const maintDate = sys.maintenance_expires_at
        ? new Date(sys.maintenance_expires_at).toLocaleDateString("de-DE")
        : "—";
      document.getElementById("sys-license").textContent = sys.license_active
        ? `Lizenz aktiv · Wartung bis ${maintDate}`
        : "Lizenz inaktiv";

      document.getElementById("sys-calls").textContent = `${sys.calls_active ?? 0} / ${sys.max_sim_calls ?? 0}`;
      document.getElementById("sys-ext").textContent = `${sys.extensions_registered ?? 0} / ${sys.extensions_total ?? 0}`;
      document.getElementById("sys-ext-sub").textContent = sys.max_user_extensions
        ? `Registriert / Gesamt (Lizenz: ${sys.max_user_extensions})`
        : "Registriert / Gesamt";

      const elTrunksVal = document.getElementById("sys-trunks");
      elTrunksVal.textContent = `${sys.trunks_registered ?? 0} / ${sys.trunks_total ?? 0}`;
      elTrunksVal.className = `sys-kpi-val ${
        sys.trunks_total > 0 && sys.trunks_registered < sys.trunks_total ? "crit" : "ok"
      }`;

      const elDiskVal = document.getElementById("sys-disk");
      elDiskVal.textContent = `${sys.disk_usage_pct ?? 0}%`;
      elDiskVal.className = `sys-kpi-val ${
        (sys.disk_usage_pct ?? 0) >= 85 ? "crit" : (sys.disk_usage_pct ?? 0) >= 70 ? "warn" : "ok"
      }`;
      document.getElementById("sys-disk-sub").textContent = `${sys.free_disk_gb ?? 0} GB frei von ${sys.total_disk_gb ?? 0} GB`;

      const services = data.services || [];
      const runningCount = services.filter((s) => s.status === "Running").length;
      const elSvcVal = document.getElementById("sys-services-sum");
      elSvcVal.textContent = services.length ? `${runningCount} / ${services.length} aktiv` : "—";
      elSvcVal.className = `sys-kpi-val ${
        sys.has_not_running_services || (services.length && runningCount < services.length) ? "crit" : "ok"
      }`;
      const lastPollStr = data.last_fast_poll
        ? new Date(data.last_fast_poll).toLocaleTimeString("de-DE")
        : "—";
      document.getElementById("sys-poll-sub").textContent = `Letzter Poll: ${lastPollStr}`;

      // Trunks Table
      const trunks = data.trunks || [];
      const onlineTrunks = trunks.filter((t) => t.is_online).length;
      document.getElementById("trunks-meta").textContent = `${onlineTrunks}/${trunks.length} online`;
      const elTrunksBody = document.getElementById("trunks-tbody");
      if (!trunks.length) {
        elTrunksBody.innerHTML = '<tr><td colspan="5" class="muted">Keine Trunks gefunden.</td></tr>';
      } else {
        elTrunksBody.innerHTML = trunks
          .map(
            (t) => `
          <tr>
            <td><span class="status-badge ${t.is_online ? "ok" : "crit"}">${t.is_online ? "Online" : "Offline"}</span></td>
            <td>${escapeHtml(t.number)}</td>
            <td>${escapeHtml(t.name)}${t.outbound_caller_id ? ` <span class="muted">(${escapeHtml(t.outbound_caller_id)})</span>` : ""}</td>
            <td>${escapeHtml(t.direction)}</td>
            <td class="num">${t.simultaneous_calls}</td>
          </tr>`
          )
          .join("");
      }

      // Services Table
      document.getElementById("services-meta").textContent = `${runningCount}/${services.length} Running`;
      const elSvcBody = document.getElementById("services-tbody");
      if (!services.length) {
        elSvcBody.innerHTML = '<tr><td colspan="3" class="muted">Keine Dienste geladen.</td></tr>';
      } else {
        elSvcBody.innerHTML = services
          .map(
            (s) => `
          <tr>
            <td><span class="status-badge ${s.status === "Running" ? "ok" : "crit"}">${escapeHtml(s.status)}</span></td>
            <td><strong>${escapeHtml(s.display_name)}</strong><br><span class="muted">${escapeHtml(s.name)}</span></td>
            <td class="num">${s.memory_mb} MB</td>
          </tr>`
          )
          .join("");
      }

      // Active Calls Table
      const calls = data.active_calls || [];
      document.getElementById("calls-meta").textContent = `${calls.length} aktiv`;
      const elCallsBody = document.getElementById("calls-tbody");
      if (!calls.length) {
        elCallsBody.innerHTML = '<tr><td colspan="3" class="muted">Aktuell keine aktiven Gespräche.</td></tr>';
      } else {
        elCallsBody.innerHTML = calls
          .map(
            (c) => `
          <tr>
            <td><span class="status-badge ${c.status.toLowerCase() === "talking" ? "ok" : "warn"}">${escapeHtml(c.status)}</span></td>
            <td>${escapeHtml(c.caller || "—")}</td>
            <td>${escapeHtml(c.callee || "—")}</td>
          </tr>`
          )
          .join("");
      }

      // Recent Events
      const events = data.events || [];
      const elEvents = document.getElementById("events-list");
      if (!events.length) {
        elEvents.innerHTML = '<p class="muted">Keine Ereignisse vorhanden.</p>';
      } else {
        elEvents.innerHTML = events
          .map((ev) => {
            const typeLower = (ev.type || "info").toLowerCase();
            const ts = ev.time ? new Date(ev.time).toLocaleString("de-DE") : "";
            return `
              <div class="event-row type-${escapeHtml(typeLower)}">
                <div class="event-head">
                  <strong>${escapeHtml(ev.source || ev.type)}</strong>
                  <span>${escapeHtml(ts)}</span>
                </div>
                <div class="event-msg">${escapeHtml(ev.message)}</div>
              </div>`;
          })
          .join("");
      }

      // 3CX Backups & 24/7 IT-Health Webhook status
      const pillHw = document.getElementById("pill-health-webhook");
      if (pillHw) {
        pillHw.textContent = data.system_alert_webhook_configured
          ? "IT-Health-Webhook: Aktiv"
          : "IT-Health-Webhook: Nicht konfiguriert (.env)";
        pillHw.className = `pill ${data.system_alert_webhook_configured ? "ok" : ""}`;
      }
      const backups = data.backups || [];
      const maxAgeH = data.backup_max_age_hours || 48;
      const elBackups = document.getElementById("backups-tbody");
      if (elBackups) {
        if (!backups.length) {
          elBackups.innerHTML = '<tr><td colspan="4" class="muted">Keine 3CX-Backups gefunden.</td></tr>';
        } else {
          elBackups.innerHTML = backups
            .slice(0, 10)
            .map((b) => {
              const dt = b.created_at ? new Date(b.created_at) : null;
              const ageH = dt ? Math.round((Date.now() - dt.getTime()) / 3600000) : 999;
              const ok = ageH <= maxAgeH;
              const ts = dt ? dt.toLocaleString("de-DE") : "—";
              return `
                <tr>
                  <td><span class="status-badge ${ok ? "ok" : "warn"}">${ok ? "Aktuell" : `${ageH}h alt`}</span></td>
                  <td><strong>${escapeHtml(b.filename)}</strong></td>
                  <td>${escapeHtml(ts)}</td>
                  <td class="num">${b.size_mb} MB</td>
                </tr>`;
            })
            .join("");
        }
      }
    } catch (_) {}
  }

  document.getElementById("btn-refresh-status").addEventListener("click", () => {
    loadPbxStatus();
    showToast("Anlagen-Status aktualisiert.");
  });

  // ------------------------------------------------------------------
  // Tab 2: Wallboards CRUD
  // ------------------------------------------------------------------
  async function loadQueues() {
    try {
      discoveredQueues = await apiJson("/api/admin/queues");
      renderQueueChips([]);
      populateReportQueueSelect();
    } catch (_) {
      discoveredQueues = [];
    }
  }

  function renderQueueChips(selectedNumbers) {
    const selected = new Set(selectedNumbers);
    elQueueChips.innerHTML = "";
    if (!discoveredQueues.length) {
      elQueueChips.innerHTML = '<span class="muted">Keine Queues erkannt (Nummern unten manuell eintragen).</span>';
      return;
    }
    for (const q of discoveredQueues) {
      const label = document.createElement("label");
      label.className = "queue-chip";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = q.number;
      cb.checked = selected.has(q.number);
      const span = document.createElement("span");
      span.textContent = `${q.number} — ${q.name}`;
      label.appendChild(cb);
      label.appendChild(span);
      elQueueChips.appendChild(label);
    }
  }

  function collectSelectedQueues() {
    const set = new Set();
    elQueueChips.querySelectorAll('input[type="checkbox"]:checked').forEach((cb) => {
      set.add(cb.value.trim());
    });
    const manual = fQueuesManual.value
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    for (const q of manual) set.add(q);
    return Array.from(set);
  }

  async function loadBoards() {
    boards = await apiJson("/api/admin/boards");
    renderBoards();
  }

  function renderBoards() {
    if (!boards.length) {
      elBoardsList.innerHTML = '<p class="muted">Noch keine Boards vorhanden.</p>';
      return;
    }
    elBoardsList.innerHTML = "";
    for (const board of boards) {
      const url = buildKioskUrl(board);
      const card = document.createElement("article");
      card.className = "board-item";

      const queuesText = board.queue_numbers.length ? board.queue_numbers.join(", ") : "Alle Queues";
      const webhookBtn = board.webhook_url
        ? `<button class="btn" data-action="test-webhook" data-slug="${escapeHtml(board.slug)}">Webhook testen</button>`
        : "";
      card.innerHTML = `
        <div class="board-item-head">
          <h3>${escapeHtml(board.name)}</h3>
          <span class="slug-badge">/${escapeHtml(board.slug)}</span>
        </div>
        <div class="board-meta">
          <div><strong>Queues:</strong> ${escapeHtml(queuesText)}</div>
          <div><strong>Wartezeit:</strong> Warn ${board.wait_warn_sec}s / Crit ${board.wait_crit_sec}s</div>
          <div><strong>Warteschlange:</strong> Warn ${board.queue_len_warn} / Crit ${board.queue_len_crit} · <strong>SLA:</strong> ≤${board.sla_target_sec}s</div>
        </div>
        <div class="kiosk-url-box" title="${escapeHtml(url)}">${escapeHtml(url)}</div>
        <div class="board-actions">
          <button class="btn btn-primary" data-action="copy" data-slug="${escapeHtml(board.slug)}">Kiosk-URL kopieren</button>
          <a class="btn" href="${escapeHtml(url)}" target="_blank" rel="noopener">Öffnen</a>
          <button class="btn" data-action="edit" data-slug="${escapeHtml(board.slug)}">Bearbeiten</button>
          ${webhookBtn}
          <button class="btn btn-danger" data-action="delete" data-slug="${escapeHtml(board.slug)}">Löschen</button>
        </div>
      `;
      elBoardsList.appendChild(card);
    }
  }

  function resetForm() {
    elEditingSlug.value = "";
    elEditorTitle.textContent = "Neues Board anlegen";
    fSlug.disabled = false;
    elRegenRow.classList.add("hidden");
    fRegenToken.checked = false;
    elForm.reset();
    fWaitWarn.value = 45;
    fWaitCrit.value = 90;
    fQlenWarn.value = 3;
    fQlenCrit.value = 6;
    fSlaTarget.value = 30;
    fWebhookCooldown.value = 300;
    renderQueueChips([]);
    elFeedback.textContent = "";
    elFeedback.className = "feedback";
  }

  function fillFormForEdit(board) {
    elEditingSlug.value = board.slug;
    elEditorTitle.textContent = `Board bearbeiten: ${board.name}`;
    fName.value = board.name;
    fSlug.value = board.slug;
    fSlug.disabled = true;
    fWaitWarn.value = board.wait_warn_sec;
    fWaitCrit.value = board.wait_crit_sec;
    fQlenWarn.value = board.queue_len_warn;
    fQlenCrit.value = board.queue_len_crit;
    fSlaTarget.value = board.sla_target_sec;
    fWebhookUrl.value = board.webhook_url || "";
    fWebhookCooldown.value = board.webhook_cooldown_sec;
    fRegenToken.checked = false;
    elRegenRow.classList.remove("hidden");

    const knownNums = new Set(discoveredQueues.map((q) => q.number));
    const manualOnly = board.queue_numbers.filter((n) => !knownNums.has(n));
    fQueuesManual.value = manualOnly.join(", ");
    renderQueueChips(board.queue_numbers);
    elFeedback.textContent = "";
    document.getElementById("editor-card").scrollIntoView({ behavior: "smooth" });
  }

  elBoardsList.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-action]");
    if (!btn) return;
    const slug = btn.dataset.slug;
    const action = btn.dataset.action;
    const board = boards.find((b) => b.slug === slug);
    if (!board) return;

    if (action === "copy") {
      const url = buildKioskUrl(board);
      try {
        await navigator.clipboard.writeText(url);
        showToast("Kiosk-URL in Zwischenablage kopiert.");
      } catch (_) {
        await uiCopyDialog(url, {
          title: "Kiosk-URL kopieren",
          message: "Die Zwischenablage ist in diesem Browser-Kontext gesperrt. Kopiere die URL direkt hier:",
        });
      }
    } else if (action === "edit") {
      fillFormForEdit(board);
    } else if (action === "test-webhook") {
      try {
        const res = await apiJson(`/api/admin/boards/${encodeURIComponent(slug)}/test-webhook`, { method: "POST" });
        showToast(`Webhook-Test gesendet (HTTP ${res.status_code}).`);
      } catch (err) {
        showToast(`Webhook-Fehler: ${err.message}`, true);
      }
    } else if (action === "delete") {
      const ok = await uiConfirm(`Board „${board.name}“ (${board.slug}) wirklich löschen?`, {
        title: "Wallboard löschen",
        confirmText: "Löschen",
        danger: true,
      });
      if (!ok) return;
      try {
        await apiJson(`/api/admin/boards/${encodeURIComponent(slug)}`, { method: "DELETE" });
        if (elEditingSlug.value === slug) resetForm();
        await loadBoards();
        showToast(`Board "${board.name}" gelöscht.`);
      } catch (err) {
        showToast(`Fehler: ${err.message}`);
      }
    }
  });

  document.getElementById("btn-new-board").addEventListener("click", () => {
    resetForm();
    fName.focus();
  });

  document.getElementById("btn-reset-form").addEventListener("click", resetForm);

  elForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!validateForm(elForm)) return;
    elFeedback.textContent = "";
    elFeedback.className = "feedback";

    const editingSlug = elEditingSlug.value;
    const payload = {
      name: fName.value.trim(),
      queue_numbers: collectSelectedQueues(),
      wait_warn_sec: Number(fWaitWarn.value),
      wait_crit_sec: Number(fWaitCrit.value),
      queue_len_warn: Number(fQlenWarn.value),
      queue_len_crit: Number(fQlenCrit.value),
      sla_target_sec: Number(fSlaTarget.value),
      webhook_url: fWebhookUrl.value.trim(),
      webhook_cooldown_sec: Number(fWebhookCooldown.value),
    };

    try {
      if (editingSlug) {
        payload.regenerate_token = fRegenToken.checked;
        await apiJson(`/api/admin/boards/${encodeURIComponent(editingSlug)}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        showToast("Board aktualisiert.");
      } else {
        payload.slug = fSlug.value.trim().toLowerCase();
        await apiJson("/api/admin/boards", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        showToast("Neues Board angelegt.");
      }
      await loadBoards();
      resetForm();
    } catch (err) {
      elFeedback.textContent = err.message;
      elFeedback.className = "feedback error";
    }
  });

  // ------------------------------------------------------------------
  // Tab 2: Auswertungen / Reporting + Audited Agent Access + Schedules
  // ------------------------------------------------------------------
  const elRepFrom = document.getElementById("rep-from");
  const elRepTo = document.getElementById("rep-to");
  const elRepQueue = document.getElementById("rep-queue");

  function isoDateOffset(daysAgo) {
    const d = new Date();
    d.setDate(d.getDate() - daysAgo);
    return d.toISOString().slice(0, 10);
  }

  function setDatePreset(preset) {
    if (preset === "today") {
      elRepFrom.value = isoDateOffset(0);
      elRepTo.value = isoDateOffset(0);
    } else if (preset === "yesterday") {
      elRepFrom.value = isoDateOffset(1);
      elRepTo.value = isoDateOffset(1);
    } else if (preset === "30d") {
      elRepFrom.value = isoDateOffset(29);
      elRepTo.value = isoDateOffset(0);
    } else {
      elRepFrom.value = isoDateOffset(6);
      elRepTo.value = isoDateOffset(0);
    }
    document.querySelectorAll(".preset-btns button").forEach((b) => {
      b.classList.toggle("btn-primary", b.dataset.preset === preset);
    });
  }

  function populateReportQueueSelect() {
    const current = elRepQueue.value;
    elRepQueue.innerHTML = '<option value="">Alle Queues</option>';
    for (const q of discoveredQueues) {
      const opt = document.createElement("option");
      opt.value = q.number;
      opt.textContent = `${q.number} — ${q.name}`;
      elRepQueue.appendChild(opt);
    }
    elRepQueue.value = current;
  }

  function fmtDelta(curr, prev, suffix = "") {
    const diff = curr - prev;
    if (prev === 0 && curr === 0) return "vs. Vorperiode: ±0";
    const sign = diff > 0 ? "+" : "";
    return `vs. Vorperiode: ${sign}${Number(diff.toFixed(1))}${suffix}`;
  }

  async function loadReports() {
    const q = new URLSearchParams({
      date_from: elRepFrom.value,
      date_to: elRepTo.value,
    });
    if (elRepQueue.value) q.set("queue", elRepQueue.value);
    try {
      const data = await apiJson(`/api/admin/reports/overview?${q.toString()}`);
      const s = data.summary || {};
      const p = data.previous_summary || {};

      document.getElementById("rep-total").textContent = String(s.total_calls ?? 0);
      document.getElementById("rep-total-delta").textContent = fmtDelta(s.total_calls ?? 0, p.total_calls ?? 0);
      document.getElementById("rep-answered").textContent = String(s.answered ?? 0);
      document.getElementById("rep-answered-delta").textContent = fmtDelta(s.answered ?? 0, p.answered ?? 0);
      document.getElementById("rep-abandon").textContent = `${(s.abandon_rate_pct ?? 0).toFixed(1).replace(".", ",")}%`;
      document.getElementById("rep-abandon-sub").textContent = `${s.abandoned ?? 0} abgebrochen`;
      document.getElementById("rep-avg-wait").textContent = `${s.avg_wait_seconds ?? 0}s`;
      document.getElementById("rep-avg-wait-delta").textContent = fmtDelta(s.avg_wait_seconds ?? 0, p.avg_wait_seconds ?? 0, "s");
      document.getElementById("rep-max-wait").textContent = `${s.max_wait_seconds ?? 0}s`;
      document.getElementById("rep-sla").textContent = `${(s.sla_pct ?? 100).toFixed(1).replace(".", ",")}%`;
      document.getElementById("rep-sla-delta").textContent = fmtDelta(s.sla_pct ?? 100, p.sla_pct ?? 100, "%");

      renderHeatmap(data.heatmap || []);
      renderDailyChart(data.daily || []);
      renderReportQueues(data.queues || []);
    } catch (err) {
      showToast(`Report-Fehler: ${err.message}`);
    }
  }

  function renderHeatmap(cells) {
    const el = document.getElementById("rep-heatmap");
    const map = new Map();
    let maxCalls = 1;
    for (const c of cells) {
      map.set(`${c.weekday}-${c.hour}`, c);
      if (c.calls > maxCalls) maxCalls = c.calls;
    }
    const days = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
    let html = '<div class="heatmap-grid"><div class="hm-head"></div>';
    for (let h = 7; h <= 20; h++) {
      html += `<div class="hm-head">${String(h).padStart(2, "0")}</div>`;
    }
    for (let d = 0; d < 7; d++) {
      html += `<div class="hm-day">${days[d]}</div>`;
      for (let h = 7; h <= 20; h++) {
        const entry = map.get(`${d}-${h}`);
        const calls = entry ? entry.calls : 0;
        const avgW = entry ? entry.avg_wait_seconds : 0;
        const alpha = calls > 0 ? Math.min(0.92, 0.16 + (calls / maxCalls) * 0.76) : 0;
        const bg = calls > 0 ? `rgba(56, 189, 248, ${alpha.toFixed(2)})` : "rgba(30, 41, 59, 0.45)";
        const title = `${days[d]} ${String(h).padStart(2, "0")}:00 — ${calls} Anrufe (Ø ${avgW}s Wartezeit)`;
        html += `<div class="hm-cell" style="background:${bg}" title="${escapeHtml(title)}">${calls || ""}</div>`;
      }
    }
    html += "</div>";
    el.innerHTML = html;
  }

  function renderDailyChart(daily) {
    const el = document.getElementById("rep-daily-chart");
    if (!daily.length) {
      el.innerHTML = '<p class="muted">Noch keine Daten im gewählten Zeitraum.</p>';
      return;
    }
    const width = 560, height = 200, padL = 34, padR = 12, padT = 16, padB = 28;
    const chartW = width - padL - padR, chartH = height - padT - padB;
    const maxVal = Math.max(5, ...daily.map((d) => d.total_calls));
    const slotW = chartW / daily.length;
    const barW = Math.min(36, Math.max(8, slotW * 0.56));

    let bars = "";
    daily.forEach((d, idx) => {
      const cx = padL + slotW * idx + slotW / 2;
      const x = cx - barW / 2;
      const ansH = (d.answered / maxVal) * chartH;
      const abdH = (d.abandoned / maxVal) * chartH;
      const yAns = padT + chartH - ansH;
      const yAbd = yAns - abdH;
      bars += `
        <rect x="${x.toFixed(1)}" y="${yAns.toFixed(1)}" width="${barW.toFixed(1)}" height="${ansH.toFixed(1)}" rx="3" fill="#38bdf8" />
        <rect x="${x.toFixed(1)}" y="${yAbd.toFixed(1)}" width="${barW.toFixed(1)}" height="${abdH.toFixed(1)}" rx="2" fill="#ef4444" />
        <text x="${cx.toFixed(1)}" y="${height - 8}" fill="#94a3b8" font-size="10" text-anchor="middle">${escapeHtml(d.date.slice(5))}</text>
      `;
    });
    el.innerHTML = `<svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none">${bars}</svg>`;
  }

  function renderReportQueues(queues) {
    document.getElementById("rep-queues-meta").textContent = `${queues.length} Queues`;
    const tbody = document.getElementById("rep-queues-tbody");
    if (!queues.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="muted">Keine Daten im gewählten Zeitraum.</td></tr>';
      return;
    }
    tbody.innerHTML = queues
      .map(
        (q) => `
      <tr>
        <td><strong>${escapeHtml(q.queue_name)}</strong> <span class="muted">(${escapeHtml(q.queue_number)})</span></td>
        <td class="num">${q.total_calls}</td>
        <td class="num">${q.answered}</td>
        <td class="num">${q.abandoned}</td>
        <td class="num">${q.abandon_rate_pct.toFixed(1).replace(".", ",")}%</td>
        <td class="num">${q.avg_wait_seconds}s</td>
        <td class="num">${q.max_wait_seconds}s</td>
        <td class="num">${q.sla_pct.toFixed(1).replace(".", ",")}%</td>
      </tr>`
      )
      .join("");
  }

  document.querySelectorAll(".preset-btns button").forEach((btn) => {
    btn.addEventListener("click", () => {
      setDatePreset(btn.dataset.preset);
      loadReports();
      loadExtendedReports();
    });
  });

  document.getElementById("btn-rep-load").addEventListener("click", () => {
    loadReports();
    loadExtendedReports();
  });
  document.getElementById("btn-rep-print").addEventListener("click", () => window.print());
  document.getElementById("btn-rep-csv").addEventListener("click", () => {
    const q = new URLSearchParams({ date_from: elRepFrom.value, date_to: elRepTo.value });
    if (elRepQueue.value) q.set("queue", elRepQueue.value);
    window.location.href = `/api/admin/reports/export.csv?${q.toString()}`;
  });

  // Audited Agent Report
  document.getElementById("agent-audit-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const reasonEl = document.getElementById("audit-reason");
    const reason = reasonEl.value.trim();
    if (reason.length < 10) {
      reasonEl.classList.add("field-invalid");
      reasonEl.focus();
      reasonEl.addEventListener("input", () => reasonEl.classList.remove("field-invalid"), { once: true });
      showToast("Bitte eine Begründung mit mindestens 10 Zeichen eingeben.", true);
      return;
    }
    try {
      const res = await apiJson("/api/admin/reports/agents", {
        method: "POST",
        body: JSON.stringify({
          date_from: elRepFrom.value,
          date_to: elRepTo.value,
          queue: elRepQueue.value || null,
          reason,
        }),
      });
      document.getElementById("agent-report-box").classList.remove("hidden");
      document.getElementById("agent-report-banner").textContent =
        `Audit-ID #${res.audit_id} protokolliert (${res.date_from} bis ${res.date_to})`;
      const tbody = document.getElementById("rep-agents-tbody");
      if (!res.agents.length) {
        tbody.innerHTML = '<tr><td colspan="6" class="muted">Keine Agenten-Daten im gewählten Zeitraum.</td></tr>';
      } else {
        tbody.innerHTML = res.agents
          .map(
            (a) => `
          <tr>
            <td><strong>${escapeHtml(a.name)}</strong></td>
            <td>#${escapeHtml(a.extension)}</td>
            <td class="num">${a.answered}</td>
            <td class="num">${a.avg_wait_seconds}s</td>
            <td class="num">${a.avg_talk_seconds}s</td>
            <td class="num">${a.sla_pct.toFixed(1).replace(".", ",")}%</td>
          </tr>`
          )
          .join("");
      }
      reasonEl.value = "";
      await loadAuditLog();
      showToast(`Agenten-Zugriff unter Audit-ID #${res.audit_id} protokolliert.`);
    } catch (err) {
      showToast(`Fehler: ${err.message}`);
    }
  });

  document.getElementById("btn-hide-agents").addEventListener("click", () => {
    document.getElementById("agent-report-box").classList.add("hidden");
  });

  async function loadAuditLog() {
    try {
      const logs = await apiJson("/api/admin/reports/audit-log");
      const el = document.getElementById("audit-log-list");
      if (!logs.length) {
        el.innerHTML = '<p class="muted">Noch keine protokollierten Zugriffe.</p>';
        return;
      }
      el.innerHTML = logs
        .map((l) => {
          const ts = new Date(l.created_at).toLocaleString("de-DE");
          return `
            <div class="event-row type-warning">
              <div class="event-head">
                <strong>#${l.id} · ${escapeHtml(l.admin_user)} (${escapeHtml(l.client_ip)})</strong>
                <span>${escapeHtml(ts)}</span>
              </div>
              <div class="event-msg">
                <strong>Zeitraum:</strong> ${escapeHtml(l.date_from)}–${escapeHtml(l.date_to)}
                ${l.queue_filter ? ` · Queue ${escapeHtml(l.queue_filter)}` : " · Alle Queues"}<br>
                <strong>Begründung:</strong> ${escapeHtml(l.reason)}
              </div>
            </div>`;
        })
        .join("");
    } catch (_) {}
  }

  // Webhook Schedules
  const elSchedFreq = document.getElementById("sched-freq");
  const elSchedWeekday = document.getElementById("sched-weekday");
  elSchedFreq.addEventListener("change", () => {
    elSchedWeekday.classList.toggle("hidden", elSchedFreq.value !== "weekly");
  });

  async function loadSchedules() {
    try {
      const list = await apiJson("/api/admin/reports/schedules");
      const el = document.getElementById("schedules-list");
      if (!list.length) {
        el.innerHTML = '<p class="muted">Noch keine automatischen Berichte eingerichtet.</p>';
        return;
      }
      const days = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
      el.innerHTML = list
        .map((s) => {
          const when = s.frequency === "weekly" ? `Wöchentlich (${days[s.weekday]} ${s.send_time})` : `Täglich (${s.send_time})`;
          return `
            <div class="sched-item">
              <div>
                <strong>${escapeHtml(s.name)}</strong><br>
                <span class="muted">${escapeHtml(when)}</span>
              </div>
              <div style="display:flex;gap:0.4rem;">
                <button class="btn" data-sched-run="${s.id}">Jetzt senden</button>
                <button class="btn btn-danger" data-sched-del="${s.id}">Löschen</button>
              </div>
            </div>`;
        })
        .join("");
    } catch (_) {}
  }

  document.getElementById("schedule-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!validateForm(ev.currentTarget)) return;
    try {
      await apiJson("/api/admin/reports/schedules", {
        method: "POST",
        body: JSON.stringify({
          name: document.getElementById("sched-name").value.trim(),
          frequency: elSchedFreq.value,
          send_time: document.getElementById("sched-time").value,
          weekday: Number(elSchedWeekday.value),
          webhook_url: document.getElementById("sched-webhook").value.trim(),
          queue_numbers: elRepQueue.value ? [elRepQueue.value] : [],
        }),
      });
      ev.target.reset();
      elSchedWeekday.classList.add("hidden");
      await loadSchedules();
      showToast("Berichts-Zeitplan gespeichert.");
    } catch (err) {
      showToast(`Fehler: ${err.message}`);
    }
  });

  document.getElementById("schedules-list").addEventListener("click", async (ev) => {
    const runBtn = ev.target.closest("button[data-sched-run]");
    const delBtn = ev.target.closest("button[data-sched-del]");
    if (runBtn) {
      try {
        const res = await apiJson(`/api/admin/reports/schedules/${runBtn.dataset.schedRun}/run`, { method: "POST" });
        showToast(`Bericht gesendet (HTTP ${res.status_code}).`);
      } catch (err) {
        showToast(`Versandfehler: ${err.message}`);
      }
    } else if (delBtn) {
      try {
        await apiJson(`/api/admin/reports/schedules/${delBtn.dataset.schedDel}`, { method: "DELETE" });
        await loadSchedules();
        showToast("Zeitplan gelöscht.");
      } catch (err) {
        showToast(`Fehler: ${err.message}`);
      }
    }
  });

  // ------------------------------------------------------------------
  // Extended 3CX Reports, Devices & Security, Routing & Sites
  // ------------------------------------------------------------------
  let cachedDevices = [];
  let cachedInboundRules = [];

  async function loadExtendedReports() {
    const q = new URLSearchParams({ date_from: elRepFrom.value, date_to: elRepTo.value });
    try {
      const data = await apiJson(`/api/admin/reports/extended?${q.toString()}`);
      document.getElementById("ext-callbacks").textContent = String(data.callbacks_count ?? 0);
      const elFcb = document.getElementById("ext-failed-cb");
      elFcb.textContent = String(data.failed_callbacks_count ?? 0);
      elFcb.className = `sys-kpi-val ${(data.failed_callbacks_count ?? 0) > 0 ? "crit" : "ok"}`;
      const elSla = document.getElementById("ext-sla-breaches");
      elSla.textContent = String(data.sla_breaches_count ?? 0);
      elSla.className = `sys-kpi-val ${(data.sla_breaches_count ?? 0) > 0 ? "warn" : "ok"}`;

      const rgs = data.ring_group_stats || [];
      const tbody = document.getElementById("ext-rg-tbody");
      if (!rgs.length) {
        tbody.innerHTML = '<tr><td colspan="4" class="muted">Keine Rufgruppen-Statistik im gewählten Zeitraum.</td></tr>';
      } else {
        tbody.innerHTML = rgs
          .map(
            (r) => `
          <tr>
            <td><strong>${escapeHtml(r.name || r.number)}</strong> <span class="muted">(${escapeHtml(r.number)})</span></td>
            <td class="num">${r.total}</td>
            <td class="num">${r.answered}</td>
            <td class="num">${r.unanswered}</td>
          </tr>`
          )
          .join("");
      }

      const staff = data.queue_staffing || [];
      const elStaff = document.getElementById("ext-staffing-tbody");
      if (elStaff) {
        elStaff.innerHTML = staff.length
          ? staff
              .map(
                (st) => `
            <tr>
              <td><strong>Queue ${escapeHtml(st.queue)}</strong></td>
              <td class="num">${st.sessions}</td>
              <td class="num">${st.unique_agents}</td>
              <td class="num">${st.total_hours} h</td>
            </tr>`
              )
              .join("")
          : '<tr><td colspan="4" class="muted">Keine Besetzungsdaten im gewählten Zeitraum.</td></tr>';
      }
    } catch (_) {}
  }

  function renderDevicesTable(filterText = "") {
    const q = filterText.trim().toLowerCase();
    const list = q
      ? cachedDevices.filter((d) =>
          `${d.vendor} ${d.model} ${d.mac} ${d.ip} ${d.firmware}`.toLowerCase().includes(q)
        )
      : cachedDevices;
    const tbody = document.getElementById("devices-tbody");
    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="muted">Keine passenden Geräte gefunden.</td></tr>';
      return;
    }
    tbody.innerHTML = list
      .map(
        (d) => `
      <tr>
        <td><span class="status-badge ${d.online ? "ok" : "crit"}">${d.online ? "Online" : "Offline"}</span></td>
        <td>${escapeHtml(d.vendor)}</td>
        <td><strong>${escapeHtml(d.model)}</strong></td>
        <td style="font-family:monospace;font-size:0.8rem;">${escapeHtml(d.mac || "—")}</td>
        <td>${escapeHtml(d.ip || "—")}</td>
        <td>${escapeHtml(d.firmware)}${d.firmware_outdated ? ' <span class="status-badge warn">Update</span>' : ""}</td>
      </tr>`
      )
      .join("");
  }

  document.getElementById("devices-search").addEventListener("input", (ev) => {
    renderDevicesTable(ev.target.value);
  });

  async function loadDevicesSecurity() {
    try {
      const data = await apiJson("/api/admin/devices-security");
      const sbcs = data.sbcs || [];
      const sbcsOn = sbcs.filter((s) => s.online).length;
      const elSbcKpi = document.getElementById("dev-sbcs-kpi");
      elSbcKpi.textContent = `${sbcsOn} / ${sbcs.length}`;
      elSbcKpi.className = `sys-kpi-val ${sbcs.length && sbcsOn < sbcs.length ? "crit" : "ok"}`;
      document.getElementById("sbcs-meta").textContent = `${sbcsOn}/${sbcs.length} verbunden`;

      document.getElementById("sbcs-tbody").innerHTML = sbcs.length
        ? sbcs
            .map(
              (s) => `
          <tr>
            <td><span class="status-badge ${s.online ? "ok" : "crit"}">${s.online ? "Online" : "Offline"}</span></td>
            <td><strong>${escapeHtml(s.name)}</strong></td>
            <td>${escapeHtml(s.version)}</td>
            <td>${escapeHtml(s.local_ip || "—")}</td>
            <td>${escapeHtml(s.public_ip || "—")}</td>
          </tr>`
            )
            .join("")
        : '<tr><td colspan="5" class="muted">Keine SBCs vorhanden.</td></tr>';

      cachedDevices = data.devices || [];
      const devOn = cachedDevices.filter((d) => d.online).length;
      const devOut = cachedDevices.filter((d) => d.firmware_outdated).length;
      document.getElementById("dev-phones-kpi").textContent = `${devOn} / ${cachedDevices.length}`;
      document.getElementById("dev-phones-sub").textContent = `${devOn} online · ${devOut} veraltete Firmware`;
      renderDevicesTable(document.getElementById("devices-search").value);

      document.getElementById("dev-blocklist-kpi").textContent = String(data.blocklist_total ?? 0);
      document.getElementById("blocklist-meta").textContent = `Gesamt: ${data.blocklist_total ?? 0}`;
      renderBlocklistRows(data.blocklist_recent || []);

      const bn = data.blacklist_numbers || [];
      document.getElementById("dev-blacknums-kpi").textContent = String(bn.length);
      document.getElementById("blacknums-meta").textContent = `${bn.length} Nummern`;
      document.getElementById("blacknums-tbody").innerHTML = bn.length
        ? bn
            .map(
              (n) => `
          <tr>
            <td><strong>${escapeHtml(n.number)}</strong></td>
            <td class="muted">${escapeHtml(n.description || "—")}</td>
            <td><button class="btn btn-danger" data-del-blacknum="${escapeHtml(n.id || n.number)}">Entfernen</button></td>
          </tr>`
            )
            .join("")
        : '<tr><td colspan="3" class="muted">Keine blockierten Rufnummern.</td></tr>';

      const pa = data.pbx_audit_log || [];
      document.getElementById("pbx-audit-meta").textContent = `${pa.length} Einträge`;
      document.getElementById("pbx-audit-list").innerHTML = pa.length
        ? pa
            .map((a) => {
              const ts = a.time ? new Date(a.time).toLocaleString("de-DE") : "";
              return `
            <div class="event-row">
              <div class="event-head">
                <strong>${escapeHtml(a.user || "System")} · ${escapeHtml(a.action)}</strong>
                <span>${escapeHtml(ts)}</span>
              </div>
              <div class="event-msg">${escapeHtml(a.object_type)} ${escapeHtml(a.object_name)} ${a.ip ? `(${escapeHtml(a.ip)})` : ""}</div>
            </div>`;
            })
            .join("")
        : '<p class="muted">Keine 3CX-Audit-Einträge vorhanden.</p>';
    } catch (err) {
      showToast(`Geräte/Sicherheit Fehler: ${err.message}`);
    }
  }

  function renderBlocklistRows(rows) {
    document.getElementById("blocklist-tbody").innerHTML = rows.length
      ? rows
          .map((b) => {
            const exp = b.expires_at ? new Date(b.expires_at).toLocaleDateString("de-DE") : "—";
            const unblockBtn =
              b.id != null
                ? `<button class="btn btn-danger" data-unblock-id="${escapeHtml(b.id)}" data-unblock-ip="${escapeHtml(b.ip)}">Entsperren</button>`
                : "—";
            return `
        <tr>
          <td style="font-family:monospace;">${escapeHtml(b.ip)}</td>
          <td>${escapeHtml(b.added_by || b.description || "—")}</td>
          <td>${escapeHtml(exp)}</td>
          <td>${unblockBtn}</td>
        </tr>`;
          })
          .join("")
      : '<tr><td colspan="4" class="muted">Keine Einträge gefunden.</td></tr>';
  }

  document.getElementById("blocklist-search-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const q = document.getElementById("blocklist-search-input").value.trim();
    try {
      const rows = await apiJson(`/api/admin/security/blocklist?q=${encodeURIComponent(q)}`);
      renderBlocklistRows(rows);
      showToast(`${rows.length} Blocklist-Treffer.`);
    } catch (err) {
      showToast(`Suche fehlgeschlagen: ${err.message}`);
    }
  });

  document.getElementById("btn-blocklist-reset").addEventListener("click", () => {
    document.getElementById("blocklist-search-input").value = "";
    loadDevicesSecurity();
  });

  document.getElementById("blocklist-tbody").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-unblock-id]");
    if (!btn) return;
    const id = btn.dataset.unblockId;
    const ip = btn.dataset.unblockIp;
    const ok = await uiConfirm(`IP „${ip}“ wirklich aus der 3CX-Blocklist entsperren?`, {
      title: "IP entsperren",
      confirmText: "Entsperren",
      danger: true,
    });
    if (!ok) return;
    try {
      await apiJson(`/api/admin/security/blocklist/${encodeURIComponent(id)}?ip=${encodeURIComponent(ip)}`, {
        method: "DELETE",
      });
      showToast(`IP ${ip} entsperrt (im Audit-Log protokolliert).`);
      await loadDevicesSecurity();
    } catch (err) {
      showToast(`Entsperren fehlgeschlagen: ${err.message}`);
    }
  });

  document.getElementById("btn-spam-check").addEventListener("click", async () => {
    const num = document.getElementById("bl-num-input").value.trim();
    if (!num) {
      showToast("Bitte zuerst eine Rufnummer eingeben.");
      return;
    }
    const box = document.getElementById("spam-result-box");
    box.classList.remove("hidden", "type-warning", "type-error");
    box.innerHTML = '<span class="muted">Prüfe Rufnummer auf Spam…</span>';
    try {
      const res = await apiJson("/api/admin/security/spam-check", {
        method: "POST",
        body: JSON.stringify({ number: num }),
      });
      const risk = res.risk_level || "unknown";
      if (risk === "high") box.classList.add("type-error");
      else if (risk === "medium") box.classList.add("type-warning");

      const badgeCls = risk === "high" ? "crit" : risk === "medium" ? "warn" : "ok";
      const badgeTxt =
        risk === "high" ? "Hohes Risiko" : risk === "medium" ? "Verdächtig" : risk === "low" ? "Unauffällig" : "Info";
      const det = res.details || {};
      const metaParts = [
        res.provider ? `Quelle: ${res.provider}` : "",
        res.cached ? "Cache" : "",
        det.line_type && det.line_type !== "—" ? `Typ: ${det.line_type}` : "",
        det.carrier && det.carrier !== "—" ? `Carrier: ${det.carrier}` : "",
        det.country && det.country !== "—" ? `Land: ${det.country}` : "",
        res.already_blocked_in_3cx ? "Bereits in 3CX gesperrt" : "",
      ].filter(Boolean);

      const quickBlockBtn =
        !res.already_blocked_in_3cx && (risk === "high" || risk === "medium")
          ? `<button type="button" class="btn btn-danger" id="btn-spam-quick-block" style="margin-top:0.5rem;">Direkt in 3CX sperren</button>`
          : "";

      box.innerHTML = `
        <div class="event-head">
          <strong><span class="status-badge ${badgeCls}">${badgeTxt}</span> ${escapeHtml(res.number)}</strong>
          <span>${escapeHtml(metaParts.join(" · "))}</span>
        </div>
        <div class="event-msg">${escapeHtml(res.summary || "")}</div>
        ${quickBlockBtn}
      `;

      const qb = document.getElementById("btn-spam-quick-block");
      if (qb) {
        qb.addEventListener("click", async () => {
          const reason = `${res.provider}: ${res.summary}`;
          try {
            await apiJson("/api/admin/security/blacklist-numbers", {
              method: "POST",
              body: JSON.stringify({ caller_id: res.number, description: reason }),
            });
            showToast(`${res.number} direkt in 3CX gesperrt.`);
            box.classList.add("hidden");
            document.getElementById("bl-num-input").value = "";
            document.getElementById("bl-desc-input").value = "";
            await loadDevicesSecurity();
          } catch (err) {
            showToast(`Sperren fehlgeschlagen: ${err.message}`);
          }
        });
      }
    } catch (err) {
      box.classList.add("type-error");
      box.innerHTML = `<span class="muted">Spam-Check Fehler: ${escapeHtml(err.message)}</span>`;
    }
  });

  document.getElementById("blacklist-add-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!validateForm(ev.currentTarget)) return;
    const callerId = document.getElementById("bl-num-input").value.trim();
    const desc = document.getElementById("bl-desc-input").value.trim();
    if (!callerId) return;
    try {
      await apiJson("/api/admin/security/blacklist-numbers", {
        method: "POST",
        body: JSON.stringify({ caller_id: callerId, description: desc }),
      });
      ev.target.reset();
      showToast(`Rufnummer ${callerId} gesperrt (im Audit-Log protokolliert).`);
      await loadDevicesSecurity();
    } catch (err) {
      showToast(`Sperren fehlgeschlagen: ${err.message}`);
    }
  });

  document.getElementById("blacknums-tbody").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-del-blacknum]");
    if (!btn) return;
    const numId = btn.dataset.delBlacknum;
    const ok = await uiConfirm(`Rufnummernsperre „${numId}“ wirklich entfernen?`, {
      title: "Sperre entfernen",
      confirmText: "Entfernen",
      danger: true,
    });
    if (!ok) return;
    try {
      await apiJson(`/api/admin/security/blacklist-numbers/${encodeURIComponent(numId)}`, {
        method: "DELETE",
      });
      showToast(`Sperre für ${numId} entfernt.`);
      await loadDevicesSecurity();
    } catch (err) {
      showToast(`Fehler: ${err.message}`);
    }
  });

  function renderInboundTable(filterText = "") {
    const q = filterText.trim().toLowerCase();
    const list = q
      ? cachedInboundRules.filter((r) =>
          `${r.did} ${r.name} ${r.office_dest} ${r.out_of_office_dest}`.toLowerCase().includes(q)
        )
      : cachedInboundRules;
    const tbody = document.getElementById("inbound-tbody");
    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="4" class="muted">Keine passenden Routing-Regeln gefunden.</td></tr>';
      return;
    }
    tbody.innerHTML = list
      .map(
        (r) => `
      <tr>
        <td style="font-family:monospace;"><strong>${escapeHtml(r.did || "—")}</strong></td>
        <td>${escapeHtml(r.name || "—")}</td>
        <td>${escapeHtml(r.office_dest)}</td>
        <td class="muted">${escapeHtml(r.out_of_office_dest)}</td>
      </tr>`
      )
      .join("");
  }

  document.getElementById("routing-search").addEventListener("input", (ev) => {
    renderInboundTable(ev.target.value);
  });

  const BUNDESLAND_CODES = ["", "BY", "TH", "BW", "BE", "BB", "HB", "HH", "HE", "MV", "NI", "NW", "RP", "SL", "SN", "ST", "SH"];
  const GROUP_HOURS_MODES = [
    { val: "Default", label: "Standard (Zeitplan)" },
    { val: "ForceOpened", label: "Erzwungen Offen" },
    { val: "ForceClosed", label: "Erzwungen Geschlossen" },
    { val: "ForceBreak", label: "Pause erzwingen" },
    { val: "ForceHoliday", label: "Feiertag erzwingen" },
  ];

  async function loadRoutingSites() {
    try {
      const data = await apiJson("/api/admin/routing-sites");
      const groups = data.groups || [];
      document.getElementById("groups-meta").textContent = `${groups.length} Abteilungen`;
      document.getElementById("groups-tbody").innerHTML = groups.length
        ? groups
            .map((g) => {
              const stateOpts = BUNDESLAND_CODES.map(
                (c) => `<option value="${c}" ${g.saved_state === c ? "selected" : ""}>${c || "—"}</option>`
              ).join("");
              const modeOpts = GROUP_HOURS_MODES.map(
                (m) => `<option value="${m.val}" ${g.hours_mode === m.val ? "selected" : ""}>${m.label}</option>`
              ).join("");
              return `
          <tr>
            <td><strong>${escapeHtml(g.name)}</strong><br><span class="muted">${escapeHtml(g.number)}</span></td>
            <td>
              <select data-group-state="${escapeHtml(g.number)}" style="background:var(--bg);border:1px solid var(--border);border-radius:6px;padding:0.28rem 0.45rem;color:var(--text);">
                ${stateOpts}
              </select>
            </td>
            <td>
              <select data-group-mode="${escapeHtml(g.number)}" style="background:var(--bg);border:1px solid var(--border);border-radius:6px;padding:0.28rem 0.45rem;color:var(--text);">
                ${modeOpts}
              </select>
            </td>
            <td>
              <button class="btn" data-apply-mode="${escapeHtml(g.number)}" data-group-name="${escapeHtml(g.name)}">Setzen</button>
            </td>
          </tr>`;
            })
            .join("")
        : '<tr><td colspan="4" class="muted">Keine Abteilungen gefunden.</td></tr>';

      const hols = data.holidays || [];
      document.getElementById("holidays-meta").textContent = `${hols.length} Feiertage`;
      document.getElementById("holidays-tbody").innerHTML = hols.length
        ? hols
            .map(
              (h) => `
          <tr>
            <td><strong>${escapeHtml(h.name)}</strong></td>
            <td>${escapeHtml(h.group)}</td>
            <td>${escapeHtml(h.date_from)}${h.date_to && h.date_to !== h.date_from ? ` – ${escapeHtml(h.date_to)}` : ""}${h.recurrent ? ' <span class="muted">(jährl.)</span>' : ""}</td>
            <td>
              ${h.id != null ? `<button class="btn btn-danger" data-del-hol="${h.id}" data-del-hol-name="${escapeHtml(h.name)}">Löschen</button>` : "—"}
            </td>
          </tr>`
            )
            .join("")
        : '<tr><td colspan="4" class="muted">Keine Feiertage eingetragen.</td></tr>';

      const rgs = data.ring_groups || [];
      document.getElementById("rgs-meta").textContent = `${rgs.length} Rufgruppen`;
      document.getElementById("rgs-tbody").innerHTML = rgs.length
        ? rgs
            .map(
              (rg) => `
          <tr>
            <td><span class="status-badge ${rg.registered ? "ok" : "crit"}">${rg.registered ? "Aktiv" : "Offline"}</span></td>
            <td>${escapeHtml(rg.number)}</td>
            <td><strong>${escapeHtml(rg.name)}</strong></td>
            <td>${escapeHtml(rg.strategy)}</td>
            <td class="num">${rg.ring_time}s</td>
          </tr>`
            )
            .join("")
        : '<tr><td colspan="5" class="muted">Keine Rufgruppen vorhanden.</td></tr>';

      cachedInboundRules = data.inbound_rules || [];
      renderInboundTable(document.getElementById("routing-search").value);
      renderHolidayGroupChips(groups);

      // EmergencyGeoLocations compliance check
      const emLocs = data.emergency_locations || [];
      const sbcCnt = data.sbc_count || 0;
      const emPill = document.getElementById("emergency-status-pill");
      if (emPill) {
        if (!emLocs.length) {
          emPill.textContent = `Warnung: 0 Notruf-Standorte hinterlegt (${sbcCnt} SBCs aktiv)`;
          emPill.className = "pill crit";
        } else if (sbcCnt > 0 && emLocs.length < sbcCnt) {
          emPill.textContent = `${emLocs.length} Notruf-Standorte (${sbcCnt} SBCs — bitte prüfen)`;
          emPill.className = "pill warn";
        } else {
          emPill.textContent = `${emLocs.length} Notruf-Standorte hinterlegt`;
          emPill.className = "pill ok";
        }
      }
      const emTbody = document.getElementById("emergency-tbody");
      if (emTbody) {
        emTbody.innerHTML = emLocs.length
          ? emLocs
              .map(
                (e) => `
            <tr>
              <td><strong>${escapeHtml(e.name)}</strong></td>
              <td>${escapeHtml(e.address)}</td>
              <td class="muted">${escapeHtml(e.location)}</td>
            </tr>`
              )
              .join("")
          : '<tr><td colspan="3" class="muted">Keine Notruf-Standorte in der 3CX hinterlegt (Admin → System → Notrufnummern / Standorte).</td></tr>';
      }
    } catch (err) {
      showToast(`Routing-Fehler: ${err.message}`);
    }
  }

  // Save Bundesland per department & apply Geschäftszeiten-Override
  document.getElementById("groups-tbody").addEventListener("change", async (ev) => {
    const sel = ev.target.closest("select[data-group-state]");
    if (!sel) return;
    const groupNumber = sel.dataset.groupState;
    const stateCode = sel.value;
    try {
      await apiJson("/api/admin/holidays/group-state", {
        method: "PUT",
        body: JSON.stringify({ group_number: groupNumber, state_code: stateCode }),
      });
      const g = cachedGroupsForHolidays.find((x) => x.number === groupNumber);
      if (g) g.saved_state = stateCode;
      showToast(`Bundesland für ${groupNumber} gespeichert (${stateCode || "entfernt"}).`);
    } catch (err) {
      showToast(`Fehler: ${err.message}`);
    }
  });

  document.getElementById("groups-tbody").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-apply-mode]");
    if (!btn) return;
    const groupNumber = btn.dataset.applyMode;
    const groupName = btn.dataset.groupName;
    const sel = document.querySelector(`select[data-group-mode="${CSS.escape(groupNumber)}"]`);
    if (!sel) return;
    const mode = sel.value;
    const ok = await uiConfirm(`Geschäftszeiten-Modus für „${groupName}“ (${groupNumber}) wirklich auf „${mode}“ setzen?`, {
      title: "Geschäftszeiten ändern",
      confirmText: "Modus setzen",
    });
    if (!ok) return;
    try {
      await apiJson("/api/admin/team-control/group-hours", {
        method: "POST",
        body: JSON.stringify({ group_number: groupNumber, mode }),
      });
      showToast(`Modus für ${groupName} auf ${mode} gesetzt (im Audit-Log protokolliert).`);
      await loadRoutingSites();
    } catch (err) {
      showToast(`Fehler: ${err.message}`);
    }
  });

  // Delete 3CX Holiday
  document.getElementById("holidays-tbody").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-del-hol]");
    if (!btn) return;
    const id = btn.dataset.delHol;
    const name = btn.dataset.delHolName;
    const ok = await uiConfirm(`Feiertag „${name}“ (ID ${id}) wirklich aus der 3CX löschen?`, {
      title: "Feiertag löschen",
      confirmText: "Löschen",
      danger: true,
    });
    if (!ok) return;
    try {
      await apiJson(`/api/admin/holidays/${encodeURIComponent(id)}`, { method: "DELETE" });
      showToast(`Feiertag "${name}" gelöscht.`);
      await loadRoutingSites();
    } catch (err) {
      showToast(`Löschfehler: ${err.message}`);
    }
  });

  // Select holiday target groups by saved Bundesland
  document.getElementById("btn-hol-groups-by-state").addEventListener("click", () => {
    const st = document.getElementById("hol-state").value;
    let matched = 0;
    document.querySelectorAll('#hol-group-chips input[type="checkbox"]').forEach((cb) => {
      const g = cachedGroupsForHolidays.find((x) => x.number === cb.value);
      const hit = Boolean(g && g.saved_state === st);
      cb.checked = hit;
      if (hit) matched += 1;
    });
    showToast(`${matched} Abteilung(en) mit Bundesland ${st} ausgewählt.`);
  });

  // Teamleiter-Steuerung: Queue-Agenten ein-/ausbuchen
  let cachedControlAgents = [];

  function renderControlAgents(filterText = "") {
    const q = filterText.trim().toLowerCase();
    const list = q
      ? cachedControlAgents.filter((a) =>
          `${a.name} ${a.extension} ${a.queues.join(" ")}`.toLowerCase().includes(q)
        )
      : cachedControlAgents;
    const tbody = document.getElementById("ctrl-agents-tbody");
    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="muted">Keine passenden Agenten gefunden.</td></tr>';
      return;
    }
    tbody.innerHTML = list
      .map(
        (a) => `
      <tr>
        <td><span class="status-badge ${a.logged_in ? "ok" : "warn"}">${a.logged_in ? "Eingeloggt" : "Abgemeldet"}</span></td>
        <td><strong>${escapeHtml(a.name)}</strong></td>
        <td>#${escapeHtml(a.extension)}</td>
        <td class="muted">${escapeHtml(a.profile)}</td>
        <td class="muted">${escapeHtml(a.queues.join(", "))}</td>
        <td>
          <button class="btn ${a.logged_in ? "btn-danger" : "btn-primary"}" data-toggle-agent="${escapeHtml(a.extension)}" data-agent-name="${escapeHtml(a.name)}" data-target-login="${a.logged_in ? "false" : "true"}">
            ${a.logged_in ? "Ausbuchen" : "Einbuchen"}
          </button>
        </td>
      </tr>`
      )
      .join("");
  }

  async function loadControlAgents() {
    try {
      cachedControlAgents = await apiJson("/api/admin/team-control/agents");
      renderControlAgents(document.getElementById("ctrl-agent-search").value);
    } catch (err) {
      showToast(`Agenten-Steuerung Fehler: ${err.message}`);
    }
  }

  document.getElementById("ctrl-agent-search").addEventListener("input", (ev) => {
    renderControlAgents(ev.target.value);
  });

  document.getElementById("ctrl-agents-tbody").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-toggle-agent]");
    if (!btn) return;
    const ext = btn.dataset.toggleAgent;
    const name = btn.dataset.agentName;
    const targetLogin = btn.dataset.targetLogin === "true";
    const actionWord = targetLogin ? "in die Queues EINBUCHEN" : "aus den Queues AUSBUCHEN";
    const ok = await uiConfirm(`Agent „${name}“ (#${ext}) wirklich ${actionWord}?`, {
      title: targetLogin ? "Agent einbuchen" : "Agent ausbuchen",
      confirmText: targetLogin ? "Einbuchen" : "Ausbuchen",
      danger: !targetLogin,
    });
    if (!ok) return;
    try {
      await apiJson("/api/admin/team-control/agent-status", {
        method: "POST",
        body: JSON.stringify({ extension: ext, logged_in: targetLogin }),
      });
      showToast(`${name} (#${ext}) ${targetLogin ? "eingebucht" : "ausgebucht"} (protokolliert).`);
      await loadControlAgents();
    } catch (err) {
      showToast(`Fehler: ${err.message}`);
    }
  });

  // ------------------------------------------------------------------
  // Feiertags-Manager (Multi-Country via .env -> 3CX)
  // ------------------------------------------------------------------
  let cachedGroupsForHolidays = [];
  let previewHolidays = [];
  let holidayConfigLoaded = false;

  async function loadHolidayConfig() {
    if (holidayConfigLoaded) return;
    try {
      const cfg = await apiJson("/api/admin/holidays/config");
      const sel = document.getElementById("hol-country");
      sel.innerHTML = (cfg.countries || [])
        .map(
          (c) =>
            `<option value="${escapeHtml(c.code)}" ${c.code === cfg.default_country ? "selected" : ""}>${escapeHtml(c.code)} — ${escapeHtml(c.name)}</option>`
        )
        .join("");
      holidayConfigLoaded = true;
    } catch (_) {}
  }

  function populateHolidayRegions(regions, currentVal) {
    const sel = document.getElementById("hol-state");
    const opts = ['<option value="">Landesweit / Nationwide</option>'];
    for (const r of regions || []) {
      const selected = r.code === currentVal ? "selected" : "";
      opts.push(`<option value="${escapeHtml(r.code)}" ${selected}>${escapeHtml(r.name)}</option>`);
    }
    sel.innerHTML = opts.join("");
  }

  document.getElementById("hol-country").addEventListener("change", () => {
    document.getElementById("hol-state").value = "";
    document.getElementById("btn-hol-preview").click();
  });

  function renderHolidayGroupChips(groups, filterText = "") {
    if (groups) cachedGroupsForHolidays = groups;
    const container = document.getElementById("hol-group-chips");
    const prevChecked = new Set(
      Array.from(container.querySelectorAll('input[type="checkbox"]:checked')).map((c) => c.value)
    );
    const q = filterText.trim().toLowerCase();
    const list = q
      ? cachedGroupsForHolidays.filter((g) => `${g.number} ${g.name}`.toLowerCase().includes(q))
      : cachedGroupsForHolidays;
    if (!list.length) {
      container.innerHTML = '<span class="muted">Keine passenden Abteilungen gefunden.</span>';
      return;
    }
    container.innerHTML = "";
    for (const g of list) {
      const label = document.createElement("label");
      label.className = "queue-chip";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = g.number;
      cb.checked = prevChecked.has(g.number);
      const span = document.createElement("span");
      span.textContent = `${g.name} (${g.number})`;
      label.appendChild(cb);
      label.appendChild(span);
      container.appendChild(label);
    }
  }

  function getSelectedHolidayGroups() {
    return Array.from(
      document.querySelectorAll('#hol-group-chips input[type="checkbox"]:checked')
    ).map((c) => c.value);
  }

  document.getElementById("hol-group-search").addEventListener("input", (ev) => {
    renderHolidayGroupChips(null, ev.target.value);
  });

  document.getElementById("btn-hol-groups-all").addEventListener("click", () => {
    document.querySelectorAll('#hol-group-chips input[type="checkbox"]').forEach((c) => (c.checked = true));
  });

  document.getElementById("btn-hol-groups-none").addEventListener("click", () => {
    document.querySelectorAll('#hol-group-chips input[type="checkbox"]').forEach((c) => (c.checked = false));
  });

  document.getElementById("hol-check-all").addEventListener("change", (ev) => {
    document.querySelectorAll('#hol-preview-tbody input[type="checkbox"]').forEach((c) => {
      c.checked = ev.target.checked;
    });
  });

  document.getElementById("btn-hol-preview").addEventListener("click", async () => {
    await loadHolidayConfig();
    const country = document.getElementById("hol-country").value;
    const year = document.getElementById("hol-year").value;
    const state = document.getElementById("hol-state").value;
    const groups = getSelectedHolidayGroups();
    const statusMsg = document.getElementById("hol-status-msg");
    statusMsg.textContent = "Lade Feiertage vom Webservice…";
    try {
      const q = new URLSearchParams({ year, country, state, groups: groups.join(",") });
      const data = await apiJson(`/api/admin/holidays/preview?${q.toString()}`);
      previewHolidays = data.holidays || [];
      populateHolidayRegions(data.regions || [], data.state || "");
      document.getElementById("hol-mgr-source").textContent =
        `Quelle: ${data.source} · ${data.country_name} / ${data.state_name} (${data.year})`;

      // Populate known HolidayPrompts datalist
      const dl = document.getElementById("hol-prompt-list");
      dl.innerHTML = (data.available_prompts || [])
        .map((p) => `<option value="${escapeHtml(p)}"></option>`)
        .join("");

      const tbody = document.getElementById("hol-preview-tbody");
      tbody.innerHTML = previewHolidays
        .map((h, idx) => {
          const checked = !h.already_exists ? "checked" : "";
          const badge = h.already_exists
            ? '<span class="status-badge warn">Bereits vorhanden</span>'
            : h.existing_count > 0
              ? `<span class="status-badge warn">In ${h.existing_count}/${h.target_count} vorh.</span>`
              : '<span class="status-badge ok">Neu</span>';
          const dateDe = `${String(h.day).padStart(2, "0")}.${String(h.month).padStart(2, "0")}.${h.year}`;
          return `
            <tr>
              <td><input type="checkbox" data-hol-idx="${idx}" ${checked} /></td>
              <td style="font-family:monospace;">${escapeHtml(dateDe)}</td>
              <td><strong>${escapeHtml(h.name)}</strong></td>
              <td>${badge}</td>
              <td class="muted">${escapeHtml(h.note || "—")}</td>
            </tr>`;
        })
        .join("");

      document.getElementById("hol-preview-wrap").classList.remove("hidden");
      document.getElementById("btn-hol-apply").classList.remove("hidden");
      statusMsg.textContent = `${previewHolidays.length} Feiertage geladen (${data.state_name} ${data.year}).`;
    } catch (err) {
      statusMsg.textContent = "";
      showToast(`Feiertags-Fehler: ${err.message}`);
    }
  });

  document.getElementById("btn-hol-apply").addEventListener("click", async () => {
    const groups = getSelectedHolidayGroups();
    if (!groups.length) {
      showToast("Bitte mindestens eine 3CX-Abteilung auswählen.");
      return;
    }
    const selected = Array.from(
      document.querySelectorAll('#hol-preview-tbody input[type="checkbox"]:checked')
    ).map((c) => previewHolidays[Number(c.dataset.holIdx)]);

    if (!selected.length) {
      showToast("Bitte mindestens einen Feiertag auswählen.");
      return;
    }

    const country = document.getElementById("hol-country").value;
    const year = Number(document.getElementById("hol-year").value);
    const state = document.getElementById("hol-state").value;
    const holidayPrompt = document.getElementById("hol-prompt").value.trim();

    const ok = await uiConfirm(
      `${selected.length} Feiertag(e) (${country}${state ? "-" + state : ""} ${year}) für ${groups.length} 3CX-Abteilung(en) wirklich anlegen?`,
      {
        title: "Feiertage in 3CX anlegen",
        confirmText: "Jetzt anlegen",
      }
    );
    if (!ok) {
      return;
    }

    const statusMsg = document.getElementById("hol-status-msg");
    statusMsg.textContent = "Schreibe Feiertage in 3CX…";
    try {
      const res = await apiJson("/api/admin/holidays/apply", {
        method: "POST",
        body: JSON.stringify({
          year,
          country,
          state,
          groups,
          holiday_prompt: holidayPrompt,
          holidays: selected.map((h) => ({
            name: h.name,
            day: h.day,
            month: h.month,
            year: h.year,
          })),
        }),
      });
      const errText = res.errors && res.errors.length ? ` · ${res.errors.length} Fehler` : "";
      statusMsg.textContent = `Fertig: ${res.created} angelegt, ${res.skipped} übersprungen${errText}.`;
      showToast(`3CX Feiertage: ${res.created} angelegt, ${res.skipped} übersprungen.`);
      await loadRoutingSites();
    } catch (err) {
      statusMsg.textContent = "";
      showToast(`Fehler beim Anlegen: ${err.message}`);
    }
  });

  setDatePreset("7d");

  // ------------------------------------------------------------------
  // Vacation & Absence Planner (All 3CX Users Presence Control)
  // ------------------------------------------------------------------
  let cachedAbsenceUsers = [];
  const USER_PROFILES = [
    { val: "Available", label: "Verfügbar (Available)" },
    { val: "Away", label: "Abwesend (Away)" },
    { val: "Out of office", label: "Urlaub / Krank (Out of office)" },
    { val: "Custom 1", label: "Benutzerdefiniert 1 (Custom 1)" },
    { val: "Custom 2", label: "Benutzerdefiniert 2 (Custom 2)" },
  ];

  function renderAbsenceUsers(filterText = "") {
    const q = filterText.trim().toLowerCase();
    const list = q
      ? cachedAbsenceUsers.filter((u) => `${u.name} ${u.extension} ${u.profile}`.toLowerCase().includes(q))
      : cachedAbsenceUsers;
    const tbody = document.getElementById("absence-users-tbody");
    if (!tbody) return;
    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="muted">Keine passenden Mitarbeiter gefunden.</td></tr>';
      return;
    }
    tbody.innerHTML = list
      .slice(0, 80)
      .map((u) => {
        const opts = USER_PROFILES.map(
          (p) => `<option value="${p.val}" ${u.profile === p.val ? "selected" : ""}>${p.label}</option>`
        ).join("");
        const badgeCls = u.profile === "Available" ? "ok" : u.profile === "Out of office" ? "crit" : "warn";
        return `
        <tr>
          <td><span class="status-badge ${badgeCls}">${escapeHtml(u.profile)}</span></td>
          <td><strong>${escapeHtml(u.name)}</strong></td>
          <td>#${escapeHtml(u.extension)}</td>
          <td>
            <select data-user-prof="${escapeHtml(u.extension)}" style="background:var(--field-bg);border:1px solid var(--separator-strong);border-radius:8px;padding:0.28rem 0.5rem;color:var(--text);">
              ${opts}
            </select>
          </td>
          <td>
            <button class="btn" data-save-prof="${escapeHtml(u.extension)}" data-user-name="${escapeHtml(u.name)}">Setzen</button>
          </td>
        </tr>`;
      })
      .join("");
  }

  async function loadAbsenceUsers() {
    try {
      cachedAbsenceUsers = await apiJson("/api/admin/team-control/users");
      renderAbsenceUsers(document.getElementById("absence-user-search").value);
    } catch (_) {}
  }

  document.getElementById("absence-user-search").addEventListener("input", (ev) => {
    renderAbsenceUsers(ev.target.value);
  });

  document.getElementById("absence-users-tbody").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-save-prof]");
    if (!btn) return;
    const ext = btn.dataset.saveProf;
    const name = btn.dataset.userName;
    const sel = document.querySelector(`select[data-user-prof="${CSS.escape(ext)}"]`);
    if (!sel) return;
    const profile = sel.value;
    const ok = await uiConfirm(`Präsenzprofil von „${name}“ (#${ext}) auf „${profile}“ ändern?`, {
      title: "Präsenzprofil ändern",
      confirmText: "Profil setzen",
    });
    if (!ok) return;
    try {
      await apiJson("/api/admin/team-control/user-profile", {
        method: "POST",
        body: JSON.stringify({ extension: ext, profile }),
      });
      showToast(`Profil für ${name} auf ${profile} gesetzt (protokolliert).`);
      await loadAbsenceUsers();
    } catch (err) {
      showToast(`Fehler: ${err.message}`);
    }
  });

  // ------------------------------------------------------------------
  // Tab 3C: Company Phonebook Editor (3CX Contacts CRUD & CSV Import/Export)
  // ------------------------------------------------------------------
  let contactsSkip = 0;
  let contactsTotal = 0;
  let contactsLetter = "";
  let cachedContacts = [];
  const CONTACTS_TOP = 50;

  function renderContactsAzBar() {
    const bar = document.getElementById("contacts-az-bar");
    if (!bar) return;
    const letters = [""].concat("ABCDEFGHIJKLMNOPQRSTUVWXYZ".split(""));
    bar.innerHTML = letters
      .map((l) => {
        const active = l === contactsLetter ? "btn-primary" : "";
        return `<button type="button" class="btn ${active}" data-az="${l}" style="min-height:26px;padding:0.15rem 0.48rem;font-size:0.75rem;">${l || "Alle"}</button>`;
      })
      .join("");
  }

  document.getElementById("contacts-az-bar").addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-az]");
    if (!btn) return;
    contactsLetter = btn.dataset.az;
    renderContactsAzBar();
    loadContacts(0);
  });

  document.getElementById("contacts-sort").addEventListener("change", () => loadContacts(0));

  document.getElementById("btn-contacts-export").addEventListener("click", () => {
    const q = document.getElementById("contacts-search-input").value.trim();
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (contactsLetter) params.set("letter", contactsLetter);
    window.location.href = `/api/admin/contacts/export.csv?${params.toString()}`;
  });

  const elContactsSyncBtn = document.getElementById("btn-contacts-sync");
  if (elContactsSyncBtn) {
    elContactsSyncBtn.addEventListener("click", async () => {
      elContactsSyncBtn.disabled = true;
      elContactsSyncBtn.textContent = "Synchronisiere…";
      try {
        const res = await apiJson("/api/admin/contacts/sync", { method: "POST" });
        showToast(`Telefonbuch synchronisiert (${(res.synced || 0).toLocaleString("de-DE")} Kontakte im lokalen Cache).`);
        await loadContacts(0);
      } catch (err) {
        showToast(`Sync fehlgeschlagen: ${err.message}`, true);
      } finally {
        elContactsSyncBtn.disabled = false;
        elContactsSyncBtn.textContent = window.sbI18n ? window.sbI18n.t("Jetzt mit 3CX syncen") : "Jetzt mit 3CX syncen";
      }
    });
  }

  renderContactsAzBar();

  async function loadContacts(skip = 0) {
    contactsSkip = Math.max(0, skip);
    const q = document.getElementById("contacts-search-input").value.trim();
    const sort = document.getElementById("contacts-sort").value || "lastname";
    const params = new URLSearchParams({ skip: String(contactsSkip), top: String(CONTACTS_TOP), sort });
    if (q) params.set("q", q);
    if (contactsLetter) params.set("letter", contactsLetter);
    try {
      const data = await apiJson(`/api/admin/contacts?${params.toString()}`);
      contactsTotal = data.total || 0;
      cachedContacts = data.items || [];
      const syncTs = data.last_synced_at
        ? new Date(data.last_synced_at).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" })
        : "—";
      const intv = data.sync_interval_min > 0 ? `${data.sync_interval_min} Min.` : "manuell";
      document.getElementById("contacts-meta").textContent =
        `${contactsTotal.toLocaleString("de-DE")} Kontakte · Cache (${syncTs} · Sync: ${intv})`;
      const end = Math.min(contactsTotal, contactsSkip + cachedContacts.length);
      document.getElementById("contacts-page-info").textContent =
        contactsTotal ? `Zeige ${contactsSkip + 1}–${end} von ${contactsTotal.toLocaleString("de-DE")}` : "0 Einträge";

      const tbody = document.getElementById("contacts-tbody");
      tbody.innerHTML = cachedContacts.length
        ? cachedContacts
            .map(
              (c) => `
          <tr>
            <td><strong>${escapeHtml(`${c.first_name} ${c.last_name}`.trim() || "—")}</strong></td>
            <td>${escapeHtml(c.company_name || "—")}${c.tag ? ` <span class="pill" style="padding:0.1rem 0.45rem;font-size:0.7rem;">${escapeHtml(c.tag)}</span>` : ""}</td>
            <td style="font-family:var(--font-mono);font-size:0.8rem;">${escapeHtml(c.phone_number || "—")}</td>
            <td style="font-family:var(--font-mono);font-size:0.8rem;">${escapeHtml(c.business || "—")}</td>
            <td class="muted">${escapeHtml(c.email || "—")}</td>
            <td style="white-space:nowrap;">
              <button class="btn" data-edit-contact="${c.id}">Bearbeiten</button>
              <button class="btn btn-danger" data-del-contact="${c.id}">Löschen</button>
            </td>
          </tr>`
            )
            .join("")
        : '<tr><td colspan="6" class="muted">Keine passenden Kontakte gefunden.</td></tr>';
    } catch (err) {
      showToast(`Telefonbuch Fehler: ${err.message}`);
    }
  }

  function resetContactForm() {
    document.getElementById("c-edit-id").value = "";
    document.getElementById("contact-editor-title").textContent = "Neuen Kontakt anlegen";
    document.getElementById("contact-form").reset();
  }

  document.getElementById("contacts-search-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    loadContacts(0);
  });

  document.getElementById("btn-contacts-prev").addEventListener("click", () => {
    if (contactsSkip > 0) loadContacts(contactsSkip - CONTACTS_TOP);
  });

  document.getElementById("btn-contacts-next").addEventListener("click", () => {
    if (contactsSkip + CONTACTS_TOP < contactsTotal) loadContacts(contactsSkip + CONTACTS_TOP);
  });

  document.getElementById("btn-contact-new").addEventListener("click", () => {
    resetContactForm();
    document.getElementById("contact-editor-card").scrollIntoView({ behavior: "smooth" });
    document.getElementById("c-first").focus();
  });

  document.getElementById("btn-contact-reset").addEventListener("click", resetContactForm);

  document.getElementById("contacts-tbody").addEventListener("click", async (ev) => {
    const editBtn = ev.target.closest("button[data-edit-contact]");
    const delBtn = ev.target.closest("button[data-del-contact]");
    if (editBtn) {
      const id = Number(editBtn.dataset.editContact);
      const c = cachedContacts.find((x) => Number(x.id) === id);
      if (!c) return;
      document.getElementById("c-edit-id").value = String(id);
      document.getElementById("contact-editor-title").textContent = `Kontakt #${id} bearbeiten`;
      document.getElementById("c-first").value = c.first_name || "";
      document.getElementById("c-last").value = c.last_name || "";
      document.getElementById("c-company").value = c.company_name || "";
      document.getElementById("c-dept").value = c.department || "";
      document.getElementById("c-business").value = c.business || "";
      document.getElementById("c-business2").value = c.business2 || "";
      document.getElementById("c-mobile").value = c.phone_number || "";
      document.getElementById("c-mobile2").value = c.mobile2 || "";
      document.getElementById("c-home").value = c.home || "";
      document.getElementById("c-fax").value = c.business_fax || "";
      document.getElementById("c-email").value = c.email || "";
      document.getElementById("c-tag").value = c.tag || "";
      document.getElementById("contact-editor-card").scrollIntoView({ behavior: "smooth" });
    } else if (delBtn) {
      const id = Number(delBtn.dataset.delContact);
      const ok = await uiConfirm(`Kontakt #${id} wirklich aus dem 3CX-Telefonbuch löschen?`, {
        title: "Kontakt löschen",
        confirmText: "Löschen",
        danger: true,
      });
      if (!ok) return;
      try {
        await apiJson(`/api/admin/contacts/${id}`, { method: "DELETE" });
        showToast(`Kontakt #${id} gelöscht.`);
        await loadContacts(contactsSkip);
      } catch (err) {
        showToast(`Löschen fehlgeschlagen: ${err.message}`);
      }
    }
  });

  document.getElementById("contact-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const editId = document.getElementById("c-edit-id").value;
    const payload = {
      first_name: document.getElementById("c-first").value.trim(),
      last_name: document.getElementById("c-last").value.trim(),
      company_name: document.getElementById("c-company").value.trim(),
      department: document.getElementById("c-dept").value.trim(),
      business: document.getElementById("c-business").value.trim(),
      business2: document.getElementById("c-business2").value.trim(),
      phone_number: document.getElementById("c-mobile").value.trim(),
      mobile2: document.getElementById("c-mobile2").value.trim(),
      home: document.getElementById("c-home").value.trim(),
      business_fax: document.getElementById("c-fax").value.trim(),
      email: document.getElementById("c-email").value.trim(),
      tag: document.getElementById("c-tag").value.trim(),
    };
    try {
      if (editId) {
        await apiJson(`/api/admin/contacts/${encodeURIComponent(editId)}`, {
          method: "PATCH",
          body: JSON.stringify(payload),
        });
        showToast(`Kontakt #${editId} aktualisiert.`);
      } else {
        await apiJson("/api/admin/contacts", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        showToast("Neuer Kontakt in 3CX angelegt.");
      }
      resetContactForm();
      await loadContacts(0);
    } catch (err) {
      showToast(`Speichern fehlgeschlagen: ${err.message}`);
    }
  });

  document.getElementById("contacts-csv-file").addEventListener("change", async (ev) => {
    const file = ev.target.files && ev.target.files[0];
    if (!file) return;
    document.getElementById("contacts-csv-text").value = await file.text();
  });

  document.getElementById("btn-contacts-import").addEventListener("click", async () => {
    const csvText = document.getElementById("contacts-csv-text").value.trim();
    if (!csvText) {
      showToast("Bitte zuerst eine CSV-Datei wählen oder Text einfügen.");
      return;
    }
    const st = document.getElementById("contacts-import-status");
    st.textContent = "Importiere Kontakte in 3CX…";
    try {
      const skipDups = document.getElementById("contacts-skip-dups").checked;
      const res = await apiJson("/api/admin/contacts/import-csv", {
        method: "POST",
        body: JSON.stringify({ csv_text: csvText, skip_duplicates: skipDups }),
      });
      st.textContent = `${res.created} angelegt, ${res.skipped || 0} Duplikate übersprungen, ${(res.errors || []).length} Fehler.`;
      showToast(`CSV-Import fertig: ${res.created} angelegt, ${res.skipped || 0} übersprungen.`);
      document.getElementById("contacts-csv-text").value = "";
      await loadContacts(0);
    } catch (err) {
      st.textContent = "";
      showToast(`Import fehlgeschlagen: ${err.message}`);
    }
  });

  // ------------------------------------------------------------------
  // Tab 5: Encrypted App Settings (Hot-Reload)
  // ------------------------------------------------------------------
  async function loadAppSettings() {
    try {
      const s = await apiJson("/api/admin/settings");
      document.getElementById("set-3cx-url").value = s.threecx_url || "";
      document.getElementById("set-3cx-cid").value = s.threecx_client_id || "";
      const el3cxKey = document.getElementById("set-3cx-key");
      el3cxKey.value = "";
      el3cxKey.placeholder = s.has_threecx_api_key
        ? "•••••••• (verschlüsselt gespeichert — leer lassen zum Beibehalten)"
        : "3CX API-Schlüssel eingeben…";
      document.getElementById("set-mock-mode").checked = Boolean(s.mock_mode);
      document.getElementById("set-verify-ssl").checked = Boolean(s.verify_ssl);

      document.getElementById("set-spam-provider").value = s.spam_provider || "";
      document.getElementById("set-spam-country").value = s.spam_default_country || "DE";
      const elSpamKey = document.getElementById("set-spam-key");
      elSpamKey.value = "";
      elSpamKey.placeholder = s.has_spam_api_key
        ? "•••••••• (verschlüsselt gespeichert — leer lassen zum Beibehalten)"
        : "API-Key eingeben…";
      document.getElementById("set-spam-partner").value = s.spam_partner_id || "";
      document.getElementById("set-spam-cache").value = s.spam_cache_days ?? 7;

      const elWh = document.getElementById("set-health-wh");
      elWh.value = "";
      elWh.placeholder = s.has_system_alert_webhook
        ? "•••••••• (Webhook verschlüsselt gespeichert — leer lassen zum Beibehalten)"
        : "https://...";
      document.getElementById("set-clear-health-wh").checked = false;
      document.getElementById("set-health-cooldown").value = s.system_alert_cooldown_sec ?? 900;
      document.getElementById("set-backup-age").value = s.backup_max_age_hours ?? 48;

      document.getElementById("set-hol-countries").value = s.holiday_countries || "DE,AT,CH,US,GB";
      document.getElementById("set-hol-default").value = s.default_holiday_country || "DE";
      const elUiLang = document.getElementById("set-ui-lang");
      if (elUiLang) elUiLang.value = s.ui_language || "de";
      const elFastPoll = document.getElementById("set-fast-poll");
      if (elFastPoll) elFastPoll.value = s.fast_poll_interval_sec ?? 5;
      const elSlowPoll = document.getElementById("set-slow-poll");
      if (elSlowPoll) elSlowPoll.value = s.slow_poll_interval_sec ?? 90;
      const elStaticPoll = document.getElementById("set-static-poll");
      if (elStaticPoll) elStaticPoll.value = s.static_poll_interval_sec ?? 600;
      const elContactsSync = document.getElementById("set-contacts-sync");
      if (elContactsSync) elContactsSync.value = s.contacts_sync_interval_min ?? 120;

      document.getElementById("set-admin-user").value = s.admin_user || "admin";
      const elAdminPass = document.getElementById("set-admin-pass");
      elAdminPass.value = "";
      elAdminPass.placeholder = s.has_custom_admin_pass
        ? "•••••••• (PBKDF2-Hash aktiv — leer lassen zum Beibehalten)"
        : "Neues sicheres Passwort setzen (empfohlen)";
    } catch (err) {
      showToast(`Einstellungen Fehler: ${err.message}`);
    }
  }

  document.getElementById("settings-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (!validateForm(ev.currentTarget)) return;
    const payload = {
      threecx_url: document.getElementById("set-3cx-url").value.trim(),
      threecx_client_id: document.getElementById("set-3cx-cid").value.trim(),
      mock_mode: document.getElementById("set-mock-mode").checked,
      verify_ssl: document.getElementById("set-verify-ssl").checked,
      spam_provider: document.getElementById("set-spam-provider").value,
      spam_default_country: document.getElementById("set-spam-country").value.trim().toUpperCase() || "DE",
      spam_partner_id: document.getElementById("set-spam-partner").value.trim(),
      spam_cache_days: Number(document.getElementById("set-spam-cache").value),
      system_alert_cooldown_sec: Number(document.getElementById("set-health-cooldown").value),
      backup_max_age_hours: Number(document.getElementById("set-backup-age").value),
      clear_system_alert_webhook: document.getElementById("set-clear-health-wh").checked,
      holiday_countries: document.getElementById("set-hol-countries").value.trim().toUpperCase(),
      default_holiday_country: document.getElementById("set-hol-default").value.trim().toUpperCase() || "DE",
      ui_language: (document.getElementById("set-ui-lang") && document.getElementById("set-ui-lang").value) || "de",
      fast_poll_interval_sec: Number(document.getElementById("set-fast-poll")?.value || 5),
      slow_poll_interval_sec: Number(document.getElementById("set-slow-poll")?.value || 90),
      static_poll_interval_sec: Number(document.getElementById("set-static-poll")?.value || 600),
      contacts_sync_interval_min: Number(document.getElementById("set-contacts-sync")?.value ?? 120),
      admin_user: document.getElementById("set-admin-user").value.trim(),
    };

    const key3cx = document.getElementById("set-3cx-key").value.trim();
    if (key3cx) payload.threecx_api_key = key3cx;
    const keySpam = document.getElementById("set-spam-key").value.trim();
    if (keySpam) payload.spam_api_key = keySpam;
    const wh = document.getElementById("set-health-wh").value.trim();
    if (wh) payload.system_alert_webhook_url = wh;
    const newPass = document.getElementById("set-admin-pass").value.trim();
    if (newPass) payload.admin_pass = newPass;

    try {
      const res = await apiJson("/api/admin/settings", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      holidayConfigLoaded = false;
      if (window.sbI18n && payload.ui_language) {
        window.sbI18n.setLang(payload.ui_language, { persist: true });
      }
      showToast(`Einstellungen verschlüsselt gespeichert (${res.updated.length} Felder).`);
      if (newPass) {
        await uiAlert("Admin-Passwort wurde geändert. Bitte melde dich beim nächsten Laden mit dem neuen Passwort an.", {
          title: "Passwort geändert",
          badge: "Sicherheit",
          buttonText: "Verstanden",
        });
      }
      await loadAppSettings();
      await loadPbxStatus();
    } catch (err) {
      showToast(`Speichern fehlgeschlagen: ${err.message}`);
    }
  });

  document.getElementById("btn-test-3cx").addEventListener("click", async () => {
    const out = document.getElementById("test-3cx-result");
    out.textContent = "Teste Verbindung zur 3CX…";
    try {
      const res = await apiJson("/api/admin/settings/test-3cx", {
        method: "POST",
        body: JSON.stringify({
          threecx_url: document.getElementById("set-3cx-url").value.trim() || null,
          threecx_client_id: document.getElementById("set-3cx-cid").value.trim() || null,
          threecx_api_key: document.getElementById("set-3cx-key").value.trim() || null,
          verify_ssl: document.getElementById("set-verify-ssl").checked,
        }),
      });
      out.textContent = `Erfolgreich! 3CX ${res.version} · Trunks ${res.trunks_registered}/${res.trunks_total} · ${res.latency_ms} ms`;
      showToast("3CX-Verbindung erfolgreich getestet.");
    } catch (err) {
      out.textContent = `Fehler: ${err.message}`;
      showToast(`3CX-Test fehlgeschlagen: ${err.message}`);
    }
  });

  document.getElementById("btn-test-health-wh").addEventListener("click", async () => {
    try {
      const res = await apiJson("/api/admin/settings/test-health-webhook", { method: "POST" });
      showToast(`IT-Health-Test-Alert gesendet (HTTP ${res.status_code}).`);
    } catch (err) {
      showToast(`Webhook-Test fehlgeschlagen: ${err.message}`);
    }
  });

  // ------------------------------------------------------------------
  // Multi-Tenant Auth Context, Tenant Switcher, Tenants & Users CRUD
  // ------------------------------------------------------------------
  const ROLE_LABELS = {
    superadmin: "Super-Admin",
    admin: "Mandanten-Admin",
    teamlead: "Teamleiter",
  };

  async function loadAuthContext() {
    try {
      currentAuth = await apiJson("/api/auth/me");
      if (window.sbI18n && currentAuth.ui_language) {
        window.sbI18n.applyTenantDefault(currentAuth.ui_language);
      }
      const u = currentAuth.user;
      const role = u.role;

      const elUserPill = document.getElementById("pill-user");
      if (elUserPill) {
        const roleTxt = ROLE_LABELS[role] || role;
        const nameTxt = u.display_name && u.display_name !== roleTxt ? u.display_name : u.username;
        elUserPill.textContent = `${nameTxt} · ${roleTxt}`;
        elUserPill.classList.remove("hidden");
      }

      // Role-based UI visibility
      const tabSettingsBtn = document.getElementById("tab-btn-settings");
      const tabTenantsBtn = document.getElementById("tab-btn-tenants");
      const elRoleSuper = document.getElementById("u-role-superadmin");
      if (tabSettingsBtn) tabSettingsBtn.classList.toggle("hidden", role === "teamlead");
      if (tabTenantsBtn) tabTenantsBtn.classList.toggle("hidden", role !== "superadmin");
      if (elRoleSuper) elRoleSuper.classList.toggle("hidden", role !== "superadmin");

      const switcher = document.getElementById("tenant-switcher");
      if (switcher) {
        if (role === "superadmin" && currentAuth.tenants.length > 0) {
          switcher.innerHTML = currentAuth.tenants
            .map(
              (t) =>
                `<option value="${t.id}" ${t.id === currentAuth.tenant.id ? "selected" : ""}>Mandant: ${escapeHtml(t.name)} (${escapeHtml(t.slug)})</option>`
            )
            .join("");
          switcher.classList.remove("hidden");
        } else {
          switcher.classList.add("hidden");
        }
      }
    } catch (_) {}
  }

  const elLogoutBtn = document.getElementById("btn-logout");
  if (elLogoutBtn) {
    elLogoutBtn.addEventListener("click", async () => {
      try {
        await apiJson("/api/auth/logout", { method: "POST" });
      } catch (_) {}
      window.location.href = "/login";
    });
  }

  const elTenantSwitcher = document.getElementById("tenant-switcher");
  if (elTenantSwitcher) {
    elTenantSwitcher.addEventListener("change", async () => {
      const tid = Number(elTenantSwitcher.value);
      if (!tid) return;
      try {
        const res = await apiJson("/api/auth/switch-tenant", {
          method: "POST",
          body: JSON.stringify({ tenant_id: tid }),
        });
        showToast(`Gewechselt zu Mandant „${res.tenant.name}“.`);
        window.location.reload();
      } catch (err) {
        showToast(`Mandantenwechsel fehlgeschlagen: ${err.message}`, true);
      }
    });
  }

  async function loadTenants() {
    const tbody = document.getElementById("tenants-tbody");
    if (!tbody) return;
    try {
      const list = await apiJson("/api/admin/tenants");
      const pill = document.getElementById("tenants-count-pill");
      if (pill) pill.textContent = `${list.length} Mandant(en)`;
      if (!list.length) {
        tbody.innerHTML = '<tr><td colspan="7" class="muted">Keine Mandanten vorhanden.</td></tr>';
        return;
      }
      tbody.innerHTML = list
        .map((t) => {
          const isCurrent = currentAuth.tenant && currentAuth.tenant.id === t.id;
          const pbxBadge = !t.active
            ? '<span class="status-badge warn">Deaktiviert</span>'
            : t.pbx_connected
            ? '<span class="status-badge ok">Verbunden</span>'
            : '<span class="status-badge crit">Getrennt</span>';
          const modeLabel = t.mock_mode ? "Mock" : (t.threecx_url || "Live");
          const delBtn =
            t.slug !== "default"
              ? `<button class="btn btn-danger btn-sm" data-del-tenant="${t.id}" data-tenant-name="${escapeHtml(t.name)}">Löschen</button>`
              : "";
          const toggleBtn =
            t.slug !== "default"
              ? `<button class="btn btn-sm" data-toggle-tenant="${t.id}" data-tenant-active="${t.active ? "false" : "true"}" data-tenant-name="${escapeHtml(t.name)}">${t.active ? "Deaktivieren" : "Aktivieren"}</button>`
              : "";
          const switchBtn =
            t.active && !isCurrent
              ? `<button class="btn btn-primary btn-sm" data-switch-tenant="${t.id}">Öffnen</button>`
              : isCurrent
              ? '<span class="pill">Aktiv</span>'
              : "";
          return `
            <tr>
              <td><strong>${escapeHtml(t.name)}</strong></td>
              <td><code>${escapeHtml(t.slug)}</code></td>
              <td>${pbxBadge}</td>
              <td class="muted">${escapeHtml(modeLabel)}</td>
              <td>${t.boards_count} / ${t.sse_clients}</td>
              <td>${t.users_count}</td>
              <td style="display:flex;gap:0.35rem;flex-wrap:wrap;">${switchBtn}${toggleBtn}${delBtn}</td>
            </tr>`;
        })
        .join("");
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted">Fehler: ${escapeHtml(err.message)}</td></tr>`;
    }
  }

  const elTenantForm = document.getElementById("tenant-create-form");
  if (elTenantForm) {
    elTenantForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!validateForm(elTenantForm)) return;
      const payload = {
        name: document.getElementById("t-name").value.trim(),
        slug: document.getElementById("t-slug").value.trim().toLowerCase(),
        threecx_url: document.getElementById("t-3cx-url").value.trim(),
        threecx_client_id: document.getElementById("t-3cx-cid").value.trim(),
        threecx_api_key: document.getElementById("t-3cx-key").value.trim(),
        mock_mode: document.getElementById("t-mock").checked,
        admin_username: document.getElementById("t-admin-user").value.trim(),
        admin_password: document.getElementById("t-admin-pass").value.trim(),
      };
      try {
        await apiJson("/api/admin/tenants", { method: "POST", body: JSON.stringify(payload) });
        elTenantForm.reset();
        document.getElementById("t-mock").checked = true;
        showToast(`Mandant „${payload.name}“ angelegt und gestartet.`);
        await loadAuthContext();
        await loadTenants();
      } catch (err) {
        showToast(`Mandant anlegen fehlgeschlagen: ${err.message}`, true);
      }
    });
  }

  const elTenantsTbody = document.getElementById("tenants-tbody");
  if (elTenantsTbody) {
    elTenantsTbody.addEventListener("click", async (ev) => {
      const swBtn = ev.target.closest("button[data-switch-tenant]");
      const togBtn = ev.target.closest("button[data-toggle-tenant]");
      const delBtn = ev.target.closest("button[data-del-tenant]");
      if (swBtn) {
        try {
          await apiJson("/api/auth/switch-tenant", {
            method: "POST",
            body: JSON.stringify({ tenant_id: Number(swBtn.dataset.switchTenant) }),
          });
          window.location.reload();
        } catch (err) {
          showToast(`Fehler: ${err.message}`, true);
        }
      } else if (togBtn) {
        const active = togBtn.dataset.tenantActive === "true";
        const name = togBtn.dataset.tenantName;
        const ok = await uiConfirm(`Mandant „${name}“ wirklich ${active ? "aktivieren" : "deaktivieren"}?`, {
          title: active ? "Mandant aktivieren" : "Mandant deaktivieren",
          confirmText: active ? "Aktivieren" : "Deaktivieren",
          danger: !active,
        });
        if (!ok) return;
        try {
          await apiJson(`/api/admin/tenants/${Number(togBtn.dataset.toggleTenant)}`, {
            method: "PATCH",
            body: JSON.stringify({ active }),
          });
          showToast(`Mandant „${name}“ ${active ? "aktiviert" : "deaktiviert"}.`);
          await loadAuthContext();
          await loadTenants();
        } catch (err) {
          showToast(`Fehler: ${err.message}`, true);
        }
      } else if (delBtn) {
        const name = delBtn.dataset.tenantName;
        const ok = await uiConfirm(
          `Mandant „${name}“ inklusive eigener Datenbank, Boards und Benutzer unwiderruflich löschen?`,
          { title: "Mandant löschen", confirmText: "Endgültig löschen", danger: true }
        );
        if (!ok) return;
        try {
          await apiJson(`/api/admin/tenants/${Number(delBtn.dataset.delTenant)}`, { method: "DELETE" });
          showToast(`Mandant „${name}“ gelöscht.`);
          await loadAuthContext();
          await loadTenants();
        } catch (err) {
          showToast(`Löschen fehlgeschlagen: ${err.message}`, true);
        }
      }
    });
  }

  async function loadUsers() {
    const tbody = document.getElementById("users-tbody");
    if (!tbody) return;
    try {
      const list = await apiJson("/api/admin/users");
      if (!list.length) {
        tbody.innerHTML = '<tr><td colspan="6" class="muted">Keine Benutzer im aktuellen Mandanten.</td></tr>';
        return;
      }
      tbody.innerHTML = list
        .map((u) => {
          const isSelf = currentAuth.user && currentAuth.user.id === u.id;
          const lastLogin = u.last_login_at ? new Date(u.last_login_at).toLocaleString("de-DE") : "—";
          const actions = isSelf
            ? '<span class="muted">Aktuelle Sitzung</span>'
            : `
              <button class="btn btn-sm" data-toggle-user="${u.id}" data-user-active="${u.active ? "false" : "true"}" data-user-name="${escapeHtml(u.username)}">${u.active ? "Sperren" : "Entsperren"}</button>
              <button class="btn btn-danger btn-sm" data-del-user="${u.id}" data-user-name="${escapeHtml(u.username)}">Löschen</button>
            `;
          return `
            <tr>
              <td><strong>${escapeHtml(u.username)}</strong></td>
              <td>${escapeHtml(u.display_name || "—")}</td>
              <td><span class="pill">${escapeHtml(ROLE_LABELS[u.role] || u.role)}</span></td>
              <td><span class="status-badge ${u.active ? "ok" : "crit"}">${u.active ? "Aktiv" : "Gesperrt"}</span></td>
              <td class="muted">${escapeHtml(lastLogin)}</td>
              <td style="display:flex;gap:0.35rem;">${actions}</td>
            </tr>`;
        })
        .join("");
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="6" class="muted">Fehler: ${escapeHtml(err.message)}</td></tr>`;
    }
  }

  const elUserCreateForm = document.getElementById("user-create-form");
  if (elUserCreateForm) {
    elUserCreateForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!validateForm(elUserCreateForm)) return;
      const payload = {
        username: document.getElementById("u-username").value.trim().toLowerCase(),
        display_name: document.getElementById("u-display").value.trim(),
        password: document.getElementById("u-pass").value,
        role: document.getElementById("u-role").value,
      };
      try {
        await apiJson("/api/admin/users", { method: "POST", body: JSON.stringify(payload) });
        elUserCreateForm.reset();
        showToast(`Benutzer „${payload.username}“ angelegt.`);
        await loadUsers();
      } catch (err) {
        showToast(`Benutzer anlegen fehlgeschlagen: ${err.message}`, true);
      }
    });
  }

  const elUsersTbody = document.getElementById("users-tbody");
  if (elUsersTbody) {
    elUsersTbody.addEventListener("click", async (ev) => {
      const togBtn = ev.target.closest("button[data-toggle-user]");
      const delBtn = ev.target.closest("button[data-del-user]");
      if (togBtn) {
        const active = togBtn.dataset.userActive === "true";
        const uname = togBtn.dataset.userName;
        const ok = await uiConfirm(`Benutzer „${uname}“ wirklich ${active ? "entsperren" : "sperren"}?`, {
          title: active ? "Benutzer entsperren" : "Benutzer sperren",
          confirmText: active ? "Entsperren" : "Sperren",
          danger: !active,
        });
        if (!ok) return;
        try {
          await apiJson(`/api/admin/users/${Number(togBtn.dataset.toggleUser)}`, {
            method: "PATCH",
            body: JSON.stringify({ active }),
          });
          showToast(`Benutzer „${uname}“ ${active ? "entsperrt" : "gesperrt"}.`);
          await loadUsers();
        } catch (err) {
          showToast(`Fehler: ${err.message}`, true);
        }
      } else if (delBtn) {
        const uname = delBtn.dataset.userName;
        const ok = await uiConfirm(`Benutzer „${uname}“ wirklich löschen?`, {
          title: "Benutzer löschen",
          confirmText: "Löschen",
          danger: true,
        });
        if (!ok) return;
        try {
          await apiJson(`/api/admin/users/${Number(delBtn.dataset.delUser)}`, { method: "DELETE" });
          showToast(`Benutzer „${uname}“ gelöscht.`);
          await loadUsers();
        } catch (err) {
          showToast(`Löschen fehlgeschlagen: ${err.message}`, true);
        }
      }
    });
  }

  // Initial load & periodic refresh (10s)
  (async () => {
    await loadAuthContext();
    await Promise.all([loadPbxStatus(), loadQueues(), loadBoards()]);
    const initialHash = window.location.hash.replace(/^#/, "");
    if (initialHash) {
      const targetBtn = document.querySelector(`.tab-btn[data-tab="${CSS.escape(initialHash)}"]`);
      if (targetBtn && !targetBtn.classList.contains("hidden")) targetBtn.click();
    }
    setInterval(loadPbxStatus, 10000);
  })();
})();
