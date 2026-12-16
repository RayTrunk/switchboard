(() => {
  "use strict";

  const BACKOFF_SCHEDULE_MS = [2000, 5000, 10000, 30000];
  const HEARTBEAT_TIMEOUT_MS = 30000;

  // Parse board slug from /board/{slug} or /t/{tenant}/board/{slug} and key from ?key=...
  const pathParts = window.location.pathname.split("/").filter(Boolean);
  let tenantSlug = "";
  let boardSlug = "";
  if (pathParts.length >= 4 && pathParts[0] === "t" && pathParts[2] === "board") {
    tenantSlug = decodeURIComponent(pathParts[1]);
    boardSlug = decodeURIComponent(pathParts[3]);
  } else if (pathParts.length >= 2) {
    boardSlug = decodeURIComponent(pathParts[1]);
  }
  const urlParams = new URLSearchParams(window.location.search);
  const readOnlyKey = urlParams.get("key") || "";

  let eventSource = null;
  let reconnectAttempt = 0;
  let reconnectTimer = null;
  let lastHeartbeatMs = Date.now();
  let isDisconnected = false;

  // DOM refs
  const elBoardName = document.getElementById("board-name");
  const elLiveDot = document.getElementById("live-dot");
  const elBadgeMock = document.getElementById("badge-mock");
  const elBadgePbxDown = document.getElementById("badge-pbx-down");
  const elAlertTicker = document.getElementById("alert-ticker");
  const elLastUpdated = document.getElementById("last-updated");
  const elLiveClock = document.getElementById("live-clock");

  const elKpiWaiting = document.getElementById("kpi-waiting");
  const elKpiWaitingSub = document.getElementById("kpi-waiting-sub");
  const elKpiWaitingCard = document.getElementById("kpi-waiting-card");

  const elKpiLongestWait = document.getElementById("kpi-longest-wait");
  const elKpiWaitSub = document.getElementById("kpi-wait-sub");
  const elKpiWaitCard = document.getElementById("kpi-wait-card");

  const elKpiActive = document.getElementById("kpi-active");
  const elKpiActiveSub = document.getElementById("kpi-active-sub");
  const elKpiActiveCard = document.getElementById("kpi-active-card");

  const elKpiAvailAgents = document.getElementById("kpi-avail-agents");
  const elKpiAgentsSub = document.getElementById("kpi-agents-sub");
  const elKpiAgentsCard = document.getElementById("kpi-agents-card");

  const elKpiAbandonRate = document.getElementById("kpi-abandon-rate");
  const elKpiAbandonSub = document.getElementById("kpi-abandon-sub");
  const elKpiAbandonCard = document.getElementById("kpi-abandon-card");

  const elKpiSla = document.getElementById("kpi-sla");
  const elKpiSlaSub = document.getElementById("kpi-sla-sub");
  const elKpiSlaCard = document.getElementById("kpi-sla-card");

  const elQueuesCount = document.getElementById("queues-count");
  const elQueuesTbody = document.getElementById("queues-tbody");
  const elAgentsGrid = document.getElementById("agents-grid");
  const elHourlyChart = document.getElementById("hourly-chart");

  const elOverlay = document.getElementById("disconnect-overlay");
  const elReconnectDetail = document.getElementById("reconnect-detail");

  function formatDuration(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const mins = Math.floor(s / 60);
    const rem = s % 60;
    return `${String(mins).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
  }

  function formatPct(val) {
    return `${(Number(val) || 0).toFixed(1).replace(".", ",")}%`;
  }

  function escapeHtml(str) {
    return String(str)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function setCardState(el, level) {
    el.classList.remove("state-ok", "state-warning", "state-critical");
    el.classList.add(`state-${level}`);
  }

  function updateClock() {
    const now = new Date();
    elLiveClock.textContent = now.toLocaleTimeString("de-DE", {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  function renderState(state) {
    document.title = `${state.board_name} — SwitchBoard`;
    elBoardName.textContent = state.board_name;

    // Alert level on body
    document.body.classList.remove("alert-ok", "alert-warning", "alert-critical");
    document.body.classList.add(`alert-${state.alert_level || "ok"}`);

    // Header indicators
    elBadgeMock.classList.toggle("hidden", !state.mock_mode);
    elBadgePbxDown.classList.toggle("hidden", state.pbx_connected !== false);

    elLiveDot.classList.remove("warn", "crit");
    if (!state.pbx_connected || state.alert_level === "critical") {
      elLiveDot.classList.add("crit");
    } else if (state.alert_level === "warning") {
      elLiveDot.classList.add("warn");
    }

    if (state.alerts && state.alerts.length > 0) {
      elAlertTicker.textContent = state.alerts.map((a) => a.message).join("  •  ");
      elAlertTicker.classList.remove("hidden", "warn");
      if (state.alert_level === "warning") elAlertTicker.classList.add("warn");
    } else {
      elAlertTicker.classList.add("hidden");
    }

    if (state.updated_at) {
      const dt = new Date(state.updated_at);
      elLastUpdated.textContent = `Stand: ${dt.toLocaleTimeString("de-DE")}`;
    }

    const s = state.summary || {};
    const t = state.thresholds || {};

    // KPI 1: Waiting Calls
    elKpiWaiting.textContent = String(s.waiting_calls ?? 0);
    elKpiWaitingSub.textContent = `Warn: ${t.queue_len_warn ?? 3} · Crit: ${t.queue_len_crit ?? 6}`;
    if ((s.waiting_calls ?? 0) >= (t.queue_len_crit ?? 6)) {
      setCardState(elKpiWaitingCard, "critical");
    } else if ((s.waiting_calls ?? 0) >= (t.queue_len_warn ?? 3)) {
      setCardState(elKpiWaitingCard, "warning");
    } else {
      setCardState(elKpiWaitingCard, "ok");
    }

    // KPI 2: Longest Wait
    elKpiLongestWait.textContent = formatDuration(s.longest_wait_seconds);
    elKpiWaitSub.textContent = `Ø heute: ${formatDuration(s.avg_wait_seconds_today)}`;
    if ((s.longest_wait_seconds ?? 0) >= (t.wait_crit_sec ?? 120)) {
      setCardState(elKpiWaitCard, "critical");
    } else if ((s.longest_wait_seconds ?? 0) >= (t.wait_warn_sec ?? 60)) {
      setCardState(elKpiWaitCard, "warning");
    } else {
      setCardState(elKpiWaitCard, "ok");
    }

    // KPI 3: Active Calls
    elKpiActive.textContent = String(s.active_calls ?? 0);
    elKpiActiveSub.textContent = `Heute angenommen: ${s.answered_today ?? 0}`;
    setCardState(elKpiActiveCard, "ok");

    // KPI 4: Available Agents
    elKpiAvailAgents.textContent = `${s.available_agents ?? 0} / ${s.total_agents ?? 0}`;
    elKpiAgentsSub.textContent = `${s.busy_agents ?? 0} im Gespräch · ${s.away_agents ?? 0} abwesend`;
    if ((s.total_agents ?? 0) > 0 && (s.available_agents ?? 0) === 0 && (s.waiting_calls ?? 0) > 0) {
      setCardState(elKpiAgentsCard, "warning");
    } else {
      setCardState(elKpiAgentsCard, "ok");
    }

    // KPI 5: Abandon Rate
    const abandonPct = Number(s.abandon_rate_pct ?? 0);
    elKpiAbandonRate.textContent = formatPct(abandonPct);
    elKpiAbandonSub.textContent = `${s.abandoned_today ?? 0} abgebrochen`;
    if (abandonPct >= 15) {
      setCardState(elKpiAbandonCard, "critical");
    } else if (abandonPct >= 8) {
      setCardState(elKpiAbandonCard, "warning");
    } else {
      setCardState(elKpiAbandonCard, "ok");
    }

    // KPI 6: SLA %
    const slaPct = Number(s.sla_pct ?? 100);
    elKpiSla.textContent = formatPct(slaPct);
    elKpiSlaSub.textContent = `Ziel: ≤ ${t.sla_target_sec ?? 30}s`;
    if (slaPct < 75) {
      setCardState(elKpiSlaCard, "critical");
    } else if (slaPct < 88) {
      setCardState(elKpiSlaCard, "warning");
    } else {
      setCardState(elKpiSlaCard, "ok");
    }

    renderQueues(state.queues || []);
    renderAgents(state.agents || []);
    renderHourlyChart(state.hourly_trend || []);
  }

  function renderQueues(queues) {
    elQueuesCount.textContent = `${queues.length} ${queues.length === 1 ? "Queue" : "Queues"}`;
    if (!queues.length) {
      elQueuesTbody.innerHTML = '<tr><td colspan="7" class="empty-cell">Keine Queues konfiguriert oder aktiv.</td></tr>';
      return;
    }

    elQueuesTbody.innerHTML = queues
      .map((q) => {
        const lvl = q.alert_level || "ok";
        return `
          <tr class="q-${lvl}">
            <td>
              <span class="q-name">${escapeHtml(q.name)}</span>
              <span class="q-num">(${escapeHtml(q.number)})</span>
            </td>
            <td class="num"><span class="pill-num ${lvl}">${q.waiting_calls}</span></td>
            <td class="num">${formatDuration(q.longest_wait_seconds)}</td>
            <td class="num">${q.active_calls}</td>
            <td class="num">${q.available_agents}</td>
            <td class="num">${q.answered_today} / ${q.abandoned_today}</td>
            <td class="num">${formatPct(q.sla_pct)}</td>
          </tr>
        `;
      })
      .join("");
  }

  function renderAgents(agents) {
    if (!agents.length) {
      elAgentsGrid.innerHTML = '<div class="empty-cell">Keine Queue-Agenten gefunden.</div>';
      return;
    }
    elAgentsGrid.innerHTML = agents
      .map((a) => {
        const statusText =
          a.status === "in_call" && a.in_call_seconds > 0
            ? `${a.status_label} (${formatDuration(a.in_call_seconds)})`
            : a.status_label;
        const qList = (a.queues || []).join(", ");
        return `
          <div class="agent-card status-${escapeHtml(a.status)}">
            <div class="agent-top">
              <span class="agent-name">${escapeHtml(a.name)}</span>
              <span class="agent-ext">#${escapeHtml(a.extension)}</span>
            </div>
            <div class="agent-bottom">
              <span class="agent-status-text">${escapeHtml(statusText)}</span>
              <span class="agent-queues">${escapeHtml(qList)}</span>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderHourlyChart(points) {
    if (!points.length) {
      elHourlyChart.innerHTML = '<span class="empty-cell">Noch keine stündlichen Snapshots vorhanden.</span>';
      return;
    }

    const width = 640;
    const height = 165;
    const padL = 34;
    const padR = 14;
    const padT = 16;
    const padB = 26;
    const chartW = width - padL - padR;
    const chartH = height - padT - padB;

    const maxVal = Math.max(
      5,
      ...points.map((p) => (p.answered || 0) + (p.abandoned || 0))
    );

    const slotW = chartW / points.length;
    const barW = Math.min(34, Math.max(10, slotW * 0.54));

    let gridSvg = "";
    for (let i = 0; i <= 3; i++) {
      const y = padT + (chartH / 3) * i;
      const val = Math.round(maxVal - (maxVal / 3) * i);
      gridSvg += `
        <line x1="${padL}" y1="${y}" x2="${width - padR}" y2="${y}" stroke="#1e293b" stroke-width="1" />
        <text x="${padL - 6}" y="${y + 4}" fill="#64748b" font-size="10" text-anchor="end">${val}</text>
      `;
    }

    let barsSvg = "";
    points.forEach((p, idx) => {
      const cx = padL + slotW * idx + slotW / 2;
      const x = cx - barW / 2;
      const ans = p.answered || 0;
      const abd = p.abandoned || 0;
      const ansH = (ans / maxVal) * chartH;
      const abdH = (abd / maxVal) * chartH;
      const yAns = padT + chartH - ansH;
      const yAbd = yAns - abdH;

      barsSvg += `
        <rect x="${x.toFixed(1)}" y="${yAns.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(0, ansH).toFixed(1)}" rx="3" fill="#38bdf8" opacity="0.88" />
        <rect x="${x.toFixed(1)}" y="${yAbd.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(0, abdH).toFixed(1)}" rx="2" fill="#ef4444" opacity="0.9" />
        <text x="${cx.toFixed(1)}" y="${height - 7}" fill="#94a3b8" font-size="10" text-anchor="middle">${escapeHtml(p.hour.slice(0, 2))}h</text>
      `;
    });

    elHourlyChart.innerHTML = `
      <svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-label="Stündlicher Anrufverlauf">
        ${gridSvg}
        ${barsSvg}
      </svg>
    `;
  }

  // ------------------------------------------------------------------
  // 24/7 SSE Connection + Heartbeat Watchdog (>30s) + Exponential Backoff
  // ------------------------------------------------------------------

  function showDisconnectOverlay(delayMs) {
    isDisconnected = true;
    elOverlay.classList.remove("hidden");
    const sec = Math.round(delayMs / 1000);
    elReconnectDetail.textContent = `Nächster Verbindungsversuch in ${sec} Sekunden…`;
  }

  function hideDisconnectOverlay() {
    isDisconnected = false;
    reconnectAttempt = 0;
    elOverlay.classList.add("hidden");
  }

  function closeEventSource() {
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }
  }

  function scheduleReconnect() {
    closeEventSource();
    if (reconnectTimer) return;

    const delayMs =
      BACKOFF_SCHEDULE_MS[Math.min(reconnectAttempt, BACKOFF_SCHEDULE_MS.length - 1)];
    reconnectAttempt += 1;
    showDisconnectOverlay(delayMs);

    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      connectSSE();
    }, delayMs);
  }

  function connectSSE() {
    closeEventSource();
    if (!boardSlug || !readOnlyKey) {
      showDisconnectOverlay(30000);
      elReconnectDetail.textContent = "Fehlender Board-Slug oder Read-Only-Key in der URL.";
      return;
    }

    const streamUrl = tenantSlug
      ? `/api/t/${encodeURIComponent(tenantSlug)}/stream/${encodeURIComponent(boardSlug)}?key=${encodeURIComponent(readOnlyKey)}`
      : `/api/stream/${encodeURIComponent(boardSlug)}?key=${encodeURIComponent(readOnlyKey)}`;
    const es = new EventSource(streamUrl);
    eventSource = es;

    es.addEventListener("state", (ev) => {
      lastHeartbeatMs = Date.now();
      if (isDisconnected) hideDisconnectOverlay();
      try {
        const state = JSON.parse(ev.data);
        renderState(state);
      } catch (err) {
        console.error("Invalid state JSON:", err);
      }
    });

    es.addEventListener("heartbeat", () => {
      lastHeartbeatMs = Date.now();
      if (isDisconnected) hideDisconnectOverlay();
    });

    es.onerror = () => {
      scheduleReconnect();
    };
  }

  // Watchdog: checks every 2s whether a heartbeat is overdue (>30s)
  setInterval(() => {
    const elapsed = Date.now() - lastHeartbeatMs;
    if (elapsed > HEARTBEAT_TIMEOUT_MS && !reconnectTimer) {
      scheduleReconnect();
    }
  }, 2000);

  updateClock();
  setInterval(updateClock, 1000);
  connectSSE();
})();
