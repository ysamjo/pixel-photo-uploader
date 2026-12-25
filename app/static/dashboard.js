(() => {
  "use strict";

  const GIB = 1024 ** 3;
  const VIEW_TITLES = {
    overview: "Übersicht",
    logs: "Protokoll",
    settings: "Einstellungen",
  };
  const ALERT_LABELS = {
    pixel_offline: "Pixel nicht erreichbar",
    watchdog_alert: "Google-Fotos-Wächter meldet Alarm",
    upload_stall: "Upload-Stillstand",
    companion_error: "App braucht manuellen Reset",
    accessibility_error: "Bedienungshilfe ausgefallen",
    watcher_error: "Watcher-Fehler",
    pixel_storage_low: "Wenig Speicher auf dem Pixel",
  };
  const SETUP_FIELD_NAMES = [
    "TransportMode",
    "CompanionToken",
    "SourceRoot",
    "StagingRoot",
    "ControlRoot",
    "InboxRoot",
    "DropboxRoot",
    "OneDriveRoot",
    "ScreenshotsRoot",
    "BatchGiB",
    "StableSeconds",
    "RescanMinutes",
    "DeepRescanDays",
    "BackupTimeoutHours",
    "NotifyUrl",
    "NotifyToken",
    "AlertStallHours",
    "AlertRepeatHours",
    "VintedGateUrl",
    "VintedGateToken",
    "VintedRoot",
  ];
  const SECRET_SETUP_FIELDS = {
    CompanionToken: "CompanionTokenSet",
    NotifyToken: "NotifyTokenSet",
    VintedGateToken: "VintedGateTokenSet",
  };
  const SERVER_LOG_RE = /^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})\s+\[([A-Z]+)\]\s*(.*)$/;
  const THEME_KEY = "ppu-color-scheme";
  const CMD_STATUS_LABELS = {
    pending: "Ausstehend",
    dispatched: "Zugestellt",
    done: "Erledigt",
    error: "Fehler",
    expired: "Abgelaufen",
  };
  const CMD_LABELS = {
    diagnose: "Diagnose abrufen",
    pull_now: "Batches jetzt abrufen",
    clear_archive: "Resilio-Papierkorb leeren",
    restart_photos: "Google Fotos neu starten",
    reset_error: "Fehler zurücksetzen",
  };

  let cmdPollTimer = null;
  let cmdPollStopAt = 0;

  const state = {
    view: "overview",
    status: null,
    report: null,
    logs: [],
    chartSpan: 7,
    selectedDay: "",
    issueFilter: "all",
    issueQuery: "",
    issueLimit: 10,
    logLevel: "all",
    logQuery: "",
    busy: false,
    connectedOnce: false,
    setupDirty: false,
  };

  const $ = (id) => document.getElementById(id);
  const darkMedia = window.matchMedia("(prefers-color-scheme: dark)");

  // ---- Formatting helpers ----
  function fmtInt(n) {
    const v = Number(n);
    if (!Number.isFinite(v)) return "–";
    return Math.round(v).toLocaleString("de-DE");
  }

  function fmtNum(n) {
    if (n === null || n === undefined || n === "") return "–";
    const v = Number(n);
    if (!Number.isFinite(v)) return "–";
    return v.toLocaleString("de-DE", { maximumFractionDigits: 2 });
  }

  function fmtGiB(bytes, digits = 2) {
    const v = Number(bytes);
    if (!Number.isFinite(v)) return "–";
    return (v / GIB).toLocaleString("de-DE", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    }) + " GiB";
  }

  function fmtGiBShort(bytes) {
    const v = Number(bytes);
    if (!Number.isFinite(v)) return "–";
    return (v / GIB).toLocaleString("de-DE", {
      maximumFractionDigits: 2,
    }) + " GiB";
  }

  function fmtDateTime(isoOrMs) {
    if (!isoOrMs) return "–";
    const d = new Date(isoOrMs);
    if (Number.isNaN(d.getTime())) return String(isoOrMs);
    return d.toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" });
  }

  function fmtShortDay(isoDay) {
    const parts = String(isoDay || "").split("-");
    return parts.length === 3 ? `${parts[2]}.${parts[1]}.` : isoDay;
  }

  function fmtClockNow() {
    return new Date().toLocaleTimeString("de-DE");
  }

  function clearEl(el) {
    while (el.firstChild) el.removeChild(el.firstChild);
  }

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k === "style" && typeof v === "object") Object.assign(node.style, v);
      else node.setAttribute(k, String(v));
    }
    for (const child of children) {
      if (child === null || child === undefined || child === false) continue;
      node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    }
    return node;
  }

  // ---- Color scheme (modern-web-guidance: light/dark/system) ----
  function getStoredTheme() {
    try {
      const v = localStorage.getItem(THEME_KEY);
      return v === "light" || v === "dark" ? v : null;
    } catch {
      return null;
    }
  }

  function setStoredTheme(value) {
    try {
      if (value === "light" || value === "dark") localStorage.setItem(THEME_KEY, value);
      else localStorage.removeItem(THEME_KEY);
    } catch {}
    applyTheme(value);
  }

  function applyTheme(stored = getStoredTheme()) {
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.content = stored || "light dark";
    const sysText = darkMedia.matches ? "Dunkel" : "Hell";
    const sysLabel = $("theme-system-label");
    if (sysLabel) sysLabel.textContent = `System (aktuell ${sysText})`;
    const current = stored || "system";
    for (const radio of document.querySelectorAll('input[name="color-scheme"]')) {
      radio.checked = radio.value === current;
    }
  }

  function toggleThemeQuick() {
    const stored = getStoredTheme();
    const sys = darkMedia.matches ? "dark" : "light";
    const rendered = stored || sys;
    const target = rendered === "dark" ? "light" : "dark";
    setStoredTheme(target === sys ? null : target);
  }

  // ---- Toast ----
  function showToast(text, kind = "ok") {
    const bar = $("toast-bar");
    if (!text) {
      bar.hidden = true;
      return;
    }
    $("toast-text").textContent = text;
    bar.dataset.kind = kind;
    bar.hidden = false;
  }

  // ---- Navigation ----
  function setView(view) {
    if (!VIEW_TITLES[view]) return;
    state.view = view;
    $("page-title").textContent = VIEW_TITLES[view];
    for (const btn of document.querySelectorAll(".nav-btn")) {
      const active = btn.dataset.view === view;
      if (active) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    }
    const configured = state.status ? Boolean(state.status.configured) : true;
    $("view-overview").hidden = view !== "overview" || !configured;
    $("view-logs").hidden = view !== "logs";
    $("view-settings").hidden = view !== "settings";
    $("unconfigured-card").hidden = configured || view === "settings";
  }

  // ---- Rendering: Alerts ----
  function renderAlerts(alerts) {
    const banner = $("alert-banner");
    const active = alerts && Array.isArray(alerts.active) ? alerts.active : [];
    if (!active.length) {
      banner.hidden = true;
      return;
    }
    const details = alerts.details || {};
    const list = $("alert-list");
    clearEl(list);
    for (const kind of active) {
      const label = ALERT_LABELS[kind] || kind;
      const msg = (details[kind] && details[kind].message) || "";
      list.appendChild(
        el("li", {}, [
          el("strong", { text: `${label}: ` }),
          document.createTextNode(msg),
        ])
      );
    }
    $("alert-notify-hint").hidden = Boolean(alerts.configured);
    banner.hidden = false;
  }

  // ---- Rendering: Overview ----
  function renderOverview() {
    const d = state.status;
    if (!d || !d.configured) return;

    const total = Number(d.catalog_files || 0);
    const verified = Number(d.completed_verified_count || 0);
    const pct = total > 0 ? Math.min(100, (100 * verified) / total) : 0;

    const pill = $("sync-pill");
    const pillLabel = $("sync-state-label");
    if (d.running) {
      pill.dataset.state = "busy";
      pillLabel.textContent = "Sync aktiv";
    } else if (d.pending === "deep") {
      pill.dataset.state = "busy";
      pillLabel.textContent = "Vollabgleich eingereiht";
    } else if (d.pending) {
      pill.dataset.state = "busy";
      pillLabel.textContent = "Sync eingereiht";
    } else {
      pill.dataset.state = "idle";
      pillLabel.textContent = "Bereit";
    }

    $("hero-pct").textContent =
      pct.toLocaleString("de-DE", { maximumFractionDigits: 1 }) + " %";
    $("hero-bar").style.width = `${pct}%`;
    $("hero-progressbar").setAttribute("aria-valuenow", String(Math.round(pct)));
    $("hero-sub").textContent = `${fmtInt(verified)} von ${fmtInt(total)} Dateien mit Rückbeleg`;

    $("kpi-catalog").textContent = fmtInt(total);
    $("kpi-verified").textContent = fmtInt(verified);
    $("kpi-verified-sub").textContent = `${fmtGiB(d.completed_verified_bytes)} belegt gesichert`;
    $("kpi-open").textContent = fmtInt(d.open_stable);
    $("kpi-open-sub").textContent = `${fmtGiB(d.open_bytes)} ausstehend`;
    $("kpi-unverified").textContent = fmtInt(d.unverified);
    $("kpi-unverified-sub").textContent = `${fmtInt(d.unverified_due)} bereit für erneuten Versuch`;

    // ETA & speed
    const bytes24h = Number(d.completed_verified_bytes_24h || 0);
    const openBytes = Number(d.open_bytes || 0);
    if (openBytes <= 0) {
      $("eta-value").textContent = "Keine offenen Daten";
    } else if (bytes24h <= 0) {
      $("eta-value").textContent = "Keine Schätzung";
    } else {
      const hours = Math.ceil((openBytes / bytes24h) * 24);
      $("eta-value").textContent =
        hours >= 48
          ? `ca. ${(hours / 24).toLocaleString("de-DE", { maximumFractionDigits: 1 })} Tage`
          : `ca. ${fmtInt(hours)} Std.`;
    }
    $("eta-sub").textContent = `${fmtGiBShort(bytes24h / 24)}/h im 24-Stunden-Mittel · nur echte Rückbelege`;

    // Night report
    const night = d.night;
    const nightBlock = $("night-block");
    if (night) {
      nightBlock.hidden = false;
      $("night-title").textContent = night.ongoing
        ? "Diese Nacht bisher (22–08 Uhr Berlin)"
        : "Letzte Nacht (22–08 Uhr Berlin)";
      $("night-gib").textContent = fmtGiB(night.receipt_bytes);
      $("night-sub").textContent =
        ` · ${fmtInt(night.receipt_count)} Belege (${fmtGiB(night.duplicate_bytes)} Duplikate separat)`;
    } else {
      nightBlock.hidden = true;
    }

    // Pixel-Übergabe
    $("px-staged").textContent = `${fmtInt(d.staged)} Dateien`;
    $("px-completed").textContent = fmtInt(d.completed);
    $("px-batch").textContent = `${fmtNum(d.batch_gib ?? 0)} GiB`;
    $("px-24h").textContent = fmtGiB(bytes24h);
    const assumedBytes24h = Number(d.completed_assumed_bytes_24h || 0);
    $("px-24h-assumed").textContent = `${fmtGiB(assumedBytes24h)} davon angenommen`;
    const assumedCount = Number(d.completed_assumed_count || 0);
    const assumedBytes = Number(d.completed_assumed_bytes || 0);
    $("px-assumed").textContent =
      assumedCount > 0 ? `${fmtInt(assumedCount)} (${fmtGiB(assumedBytes)})` : "0";
    $("px-blocked").textContent = fmtInt(d.blocked);

    const wd = d.photos_watchdog && d.photos_watchdog.message;
    $("px-watchdog").textContent = wd || "Google-Fotos-Wächter ohne Statusmeldung.";

    // Einstellungen & Pfade
    $("cfg-rescan").textContent = `alle ${fmtInt(d.rescan_minutes)} min`;
    $("cfg-deep-rescan").textContent = `alle ${fmtNum(d.deep_rescan_days)} Tage`;
    $("cfg-stable").textContent = `${fmtInt(d.stable_seconds)} s`;
    $("cfg-timeout").textContent = `nach ${fmtNum(d.backup_timeout_hours)} h ohne Beleg`;
    $("cfg-archive").textContent = d.archive || "–";
    $("cfg-staging").textContent = d.staging || "–";
    $("cfg-control").textContent = d.control || "–";
  }

  // ---- Rendering: Chart, Storage, Companion, Issues ----
  function renderChart() {
    const barsEl = $("chart-bars");
    clearEl(barsEl);
    const daysObj = (state.report && state.report.days) || {};
    const countObj = (state.report && state.report.days_count) || {};
    const entries = Object.entries(daysObj).slice(-state.chartSpan);

    if (!entries.length) {
      barsEl.appendChild(el("p", { class: "muted-note", text: "Kein Verlauf verfügbar." }));
      $("chart-start").textContent = "–";
      $("chart-summary").textContent = "–";
      return;
    }

    const max = Math.max(1, ...entries.map(([, val]) => Number(val || 0)));
    let total = 0;

    for (const [day, rawVal] of entries) {
      const val = Number(rawVal || 0);
      total += val;
      const cnt = Number(countObj[day] || 0);
      const pct = val > 0 ? Math.max(3, (val / max) * 100) : 2;
      const isSelected = day === state.selectedDay;
      const label = `${fmtShortDay(day)} · ${fmtGiBShort(val)} (${fmtInt(cnt)} Dateien)`;
      const btn = el(
        "button",
        {
          type: "button",
          class: "bar-btn",
          "aria-label": label,
          title: label,
          "aria-pressed": isSelected ? "true" : "false",
        },
        [el("span", { class: "bar-col", style: { height: `${pct}%` } })]
      );
      btn.addEventListener("click", () => {
        state.selectedDay = state.selectedDay === day ? "" : day;
        renderChart();
      });
      barsEl.appendChild(btn);
    }

    $("chart-start").textContent = fmtShortDay(entries[0][0]);
    const chosen = entries.find(([d]) => d === state.selectedDay);
    if (chosen) {
      const cnt = Number(countObj[chosen[0]] || 0);
      $("chart-summary").textContent = `${fmtShortDay(chosen[0])}: ${fmtGiBShort(chosen[1])} (${fmtInt(cnt)} Dateien)`;
    } else {
      $("chart-summary").textContent = `${fmtGiBShort(total)} bestätigt (${entries.length} Tage)`;
    }
  }

  function renderStorage() {
    const wrap = $("storage-content");
    clearEl(wrap);
    const disk = state.report && state.report.storage;
    if (!disk || !disk.total_bytes) {
      wrap.appendChild(
        el("p", {
          class: "muted-note",
          text: "Keine Speichermeldung vom Companion (ab Companion 1.2.19).",
        })
      );
      return;
    }

    const free = Number(disk.free_bytes || 0);
    const total = Number(disk.total_bytes || 0);
    const usedPct = total > 0 ? Math.min(100, Math.max(0, ((total - free) / total) * 100)) : 0;
    const rawBatch = Number((state.status && state.status.batch_gib) || 5);
    const batchGiB = Number.isFinite(rawBatch) ? Math.min(10, Math.max(0.25, rawBatch)) : 5;
    const isLow = free < batchGiB * GIB;

    wrap.appendChild(
      el("p", {
        class: "stat-line",
        text: `${fmtGiBShort(free)} von ${fmtGiBShort(total)} frei`,
      })
    );
    wrap.appendChild(
      el("div", { class: "storage-bar", "aria-hidden": "true" }, [
        el("div", {
          class: `storage-bar-fill${isLow ? " low" : ""}`,
          style: { width: `${usedPct}%` },
        }),
      ])
    );
    wrap.appendChild(
      el("p", {
        class: "muted-note",
        text: `Gemessen: ${fmtDateTime(disk.observed_at || disk.observed_epoch_ms)}`,
      })
    );

    if (disk.stale) {
      wrap.appendChild(el("p", { class: "warn-text", text: "Messung älter als eine Stunde." }));
    } else if (isLow) {
      wrap.appendChild(
        el("p", {
          class: "warn-text",
          text: `Weniger Platz als eine Batchgröße (${batchGiB.toLocaleString("de-DE")} GiB)!`,
        })
      );
    }
  }

  function renderCompanion() {
    const comp = state.report && state.report.companion;
    const recent = (comp && Array.isArray(comp.recent) ? comp.recent : []);
    const important = (comp && Array.isArray(comp.important) ? comp.important : []);

    // Mini preview in overview
    const miniWrap = $("px-companion-preview");
    const miniList = $("px-companion-list");
    clearEl(miniList);
    if (recent.length) {
      for (const line of recent.slice(-4).reverse()) {
        miniList.appendChild(el("li", { text: line }));
      }
      miniWrap.hidden = false;
    } else {
      miniWrap.hidden = true;
    }

    // Full cards in logs view (prefer fresher HTTP log tail only when companion_link is online)
    const linkObj = state.report && state.report.companion_link;
    const linkHb = linkObj && linkObj.online ? linkObj.last_heartbeat : null;
    const httpTail = linkHb && Array.isArray(linkHb.log_tail) && linkHb.log_tail.length ? linkHb.log_tail : [];
    const shownRecent = httpTail.length ? httpTail : recent;
    const grid = $("companion-logs-grid");
    if (shownRecent.length || important.length) {
      grid.hidden = false;
      $("companion-recent-pre").textContent = shownRecent.length
        ? shownRecent.join("\n")
        : "(keine aktuellen Meldungen)";
      $("companion-important-pre").textContent = important.length
        ? important.join("\n")
        : "(keine Phasenwechsel oder Fehler)";
    } else {
      grid.hidden = true;
    }
  }

  function fmtAge(seconds) {
    if (seconds === null || seconds === undefined || !Number.isFinite(Number(seconds))) return "";
    const s = Math.max(0, Math.round(Number(seconds)));
    if (s < 60) return `vor ${s} s`;
    const m = Math.floor(s / 60);
    if (m < 60) return `vor ${m} min`;
    const h = Math.floor(m / 60);
    return `vor ${h} h`;
  }

  function fmtUptime(seconds) {
    const s = Number(seconds);
    if (!Number.isFinite(s) || s <= 0) return "";
    const d = Math.floor(s / 86400);
    const h = Math.floor((s % 86400) / 3600);
    const m = Math.floor((s % 3600) / 60);
    if (d > 0) return `${d} T ${h} h`;
    if (h > 0) return `${h} h ${m} min`;
    return `${m} min`;
  }

  function renderCompanionLink(linkData) {
    const link = linkData || (state.report && state.report.companion_link) || null;
    const pill = $("live-link-pill");
    const statusEl = $("live-link-status");
    const hintEl = $("live-link-hint");
    const grid = $("live-telemetry-grid");
    const histWrap = $("live-cmd-history");
    const listEl = $("live-cmd-list");

    const hb = link && link.last_heartbeat ? link.last_heartbeat : null;
    if (!link || !hb) {
      pill.dataset.state = "idle";
      statusEl.textContent = "Kein HTTP-Kontakt";
      hintEl.textContent =
        "Direkter Diagnose- und Steuerkanal ohne ADB (ab Companion 1.2.20). Startet nach jedem Pixel-Neustart automatisch mit.";
      grid.hidden = true;
    } else {
      const ageLabel = fmtAge(link.age_seconds);
      if (link.online) {
        pill.dataset.state = "idle";
        statusEl.textContent = ageLabel ? `Live verbunden (${ageLabel})` : "Live verbunden";
      } else {
        pill.dataset.state = "busy";
        statusEl.textContent = ageLabel ? `Zuletzt ${ageLabel}` : "Getrennt";
      }
      const up = fmtUptime(hb.uptime_seconds);
      const detail = hb.detail || hb.service_status || "";
      hintEl.textContent = [detail, up ? `Pixel-Laufzeit: ${up}` : ""].filter(Boolean).join(" · ");

      $("tele-ip").textContent = hb.wifi_ip || "–";
      if (hb.battery_pct !== null && hb.battery_pct !== undefined) {
        $("tele-battery").textContent = `${hb.battery_pct} %${hb.charging ? " (lädt)" : ""}`;
      } else {
        $("tele-battery").textContent = "–";
      }
      $("tele-phase").textContent = hb.phase || "–";
      $("tele-a11y").textContent = hb.accessibility_enabled ? "Aktiv" : "Fehlt";
      $("tele-remaining").textContent =
        hb.photos_remaining !== null && hb.photos_remaining !== undefined && hb.photos_remaining >= 0
          ? fmtInt(hb.photos_remaining)
          : "–";
      $("tele-version").textContent = hb.app_version ? `v${hb.app_version}` : "–";
      grid.hidden = false;
    }

    const cmds = link && Array.isArray(link.commands) ? link.commands.slice(0, 5) : [];
    clearEl(listEl);
    if (!cmds.length) {
      histWrap.hidden = true;
    } else {
      histWrap.hidden = false;
      for (const c of cmds) {
        const label = c.label || CMD_LABELS[c.action] || c.action;
        const st = c.status || "pending";
        const stText = CMD_STATUS_LABELS[st] || st;
        const when = fmtDateTime(c.finished_at || c.dispatched_at || c.created_at);
        listEl.appendChild(
          el("div", { class: "cmd-row" }, [
            el("strong", { text: label }),
            el("span", { class: "cmd-status", "data-status": st, text: stText }),
            el("span", { class: "cmd-result", text: c.result || (st === "pending" ? "Wartet auf nächsten Pixel-Kontakt …" : "") }),
            el("time", { class: "event-time", text: when }),
          ])
        );
      }
    }

    const hasPending = cmds.some((c) => c.status === "pending" || c.status === "dispatched");
    if (hasPending) startCmdPolling(false);
    else stopCmdPolling();
  }

  function stopCmdPolling() {
    if (cmdPollTimer) {
      clearInterval(cmdPollTimer);
      cmdPollTimer = null;
    }
  }

  function startCmdPolling(resetDeadline = false) {
    if (resetDeadline || !cmdPollTimer) {
      cmdPollStopAt = Date.now() + 120000;
    }
    if (cmdPollTimer) return;
    cmdPollTimer = setInterval(async () => {
      if (Date.now() > cmdPollStopAt) {
        stopCmdPolling();
        return;
      }
      try {
        const res = await fetch("/api/companion/link", {
          cache: "no-store",
          signal: AbortSignal.timeout(5000),
        });
        if (!res.ok) return;
        const link = await res.json();
        if (state.report) state.report.companion_link = link;
        renderCompanionLink(link);
        renderCompanion();
      } catch {}
    }, 4000);
  }

  async function sendCompanionCommand(action) {
    const label = CMD_LABELS[action] || action;
    if (
      (action === "reset_error" || action === "restart_photos") &&
      !window.confirm(`Befehl „${label}“ ans Pixel senden?`)
    ) {
      return;
    }
    try {
      const res = await fetch("/api/companion/command", {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ action }),
      });
      const body = await res.json();
      if (!res.ok || !body.ok) {
        throw new Error(body.detail || body.message || "Befehl abgelehnt");
      }
      showToast(`Befehl „${label}“ eingereiht – Pixel holt ihn beim nächsten Takt ab.`, "ok");
      const linkRes = await fetch("/api/companion/link", { cache: "no-store" });
      if (linkRes.ok) {
        const link = await linkRes.json();
        if (state.report) state.report.companion_link = link;
        startCmdPolling(true);
        renderCompanionLink(link);
      }
    } catch (err) {
      showToast(err.message || "Fernbefehl konnte nicht eingereiht werden.", "err");
    }
  }

  function renderIssues() {
    const all = (state.report && Array.isArray(state.report.issues)) ? state.report.issues : null;
    const title = $("issues-title");
    const listEl = $("issues-list");
    const moreBtn = $("issues-more");
    const searchWrap = $("issues-search-wrap");
    clearEl(listEl);

    if (!all) {
      title.textContent = "Problemdateien";
      searchWrap.hidden = true;
      moreBtn.hidden = true;
      listEl.appendChild(el("p", { class: "muted-note", text: "Dashboard-Daten nicht verfügbar." }));
      return;
    }

    title.textContent = `Problemdateien (${fmtInt(all.length)})`;
    if (!all.length) {
      searchWrap.hidden = true;
      moreBtn.hidden = true;
      listEl.appendChild(
        el("p", { class: "muted-note", text: "Keine blockierten oder unbestätigten Dateien." })
      );
      return;
    }

    searchWrap.hidden = false;
    const q = state.issueQuery.trim().toLowerCase();
    const filtered = all.filter((item) => {
      if (state.issueFilter !== "all" && item.status !== state.issueFilter) return false;
      if (!q) return true;
      return `${item.path || ""} ${item.status || ""} ${item.reason || ""}`
        .toLowerCase()
        .includes(q);
    });

    if (!filtered.length) {
      moreBtn.hidden = true;
      listEl.appendChild(el("p", { class: "muted-note", text: "Keine Treffer für diesen Filter." }));
      return;
    }

    for (const item of filtered.slice(0, state.issueLimit)) {
      const pathCell = el("div", { class: "issue-path" }, [
        document.createTextNode(item.path || "(unbekannter Pfad)"),
        item.size ? el("span", { class: "issue-size", text: fmtGiBShort(item.size) }) : null,
      ]);
      const badge = el("span", {
        class: "issue-badge",
        "data-status": item.status || "",
        text: item.status || "Hinweis",
      });
      const detailChildren = [document.createTextNode(item.reason || "Keine Ursache angegeben")];
      if (item.retry) {
        detailChildren.push(
          el("p", {
            class: "issue-retry",
            text: `Neuer Versuch frühestens: ${fmtDateTime(item.retry)}`,
          })
        );
      }
      const detailCell = el("div", { class: "issue-detail" }, detailChildren);
      listEl.appendChild(el("div", { class: "issue-row" }, [pathCell, badge, detailCell]));
    }

    if (state.issueLimit < filtered.length) {
      moreBtn.hidden = false;
      moreBtn.textContent = `Weitere anzeigen (${fmtInt(filtered.length - state.issueLimit)})`;
    } else {
      moreBtn.hidden = true;
    }
  }

  // ---- Rendering: Logs ----
  function parseLogLine(raw) {
    const m = SERVER_LOG_RE.exec(raw);
    if (!m) {
      return { date: "", time: "", level: "INFO", message: raw };
    }
    return { date: m[1], time: m[2], level: m[3], message: m[4] };
  }

  function buildEventRow(raw) {
    const p = parseLogLine(raw);
    return el("div", { class: "event-row" }, [
      el("span", { class: "lvl-badge", "data-lvl": p.level, text: p.level }),
      el("span", { class: "event-msg", text: p.message }),
      p.time ? el("time", { class: "event-time", text: p.time, title: `${p.date} ${p.time}` }) : null,
    ]);
  }

  function renderLogs() {
    const recentEl = $("recent-logs");
    const fullEl = $("full-logs");
    clearEl(recentEl);
    clearEl(fullEl);

    const recentSlice = state.logs.slice(0, 6);
    if (!recentSlice.length) {
      recentEl.appendChild(el("p", { class: "muted-note", text: "(noch kein Protokoll)" }));
    } else {
      for (const line of recentSlice) recentEl.appendChild(buildEventRow(line));
    }

    const q = state.logQuery.trim().toLowerCase();
    const filtered = state.logs.filter((line) => {
      const p = parseLogLine(line);
      if (state.logLevel === "ok" && p.level !== "OK") return false;
      if (state.logLevel === "warn" && p.level !== "WARN" && p.level !== "ERROR") return false;
      if (q && !line.toLowerCase().includes(q)) return false;
      return true;
    });

    if (!filtered.length) {
      fullEl.appendChild(el("p", { class: "muted-note", text: "Keine Einträge gefunden." }));
    } else {
      for (const line of filtered) fullEl.appendChild(buildEventRow(line));
    }
  }

  // ---- Rendering: Setup form ----
  function populateSetupForm(force = false) {
    if (state.setupDirty && !force) return;
    const setup = (state.status && state.status.setup) || {};
    for (const name of SETUP_FIELD_NAMES) {
      const input = $(`f-${name}`);
      if (!input) continue;
      if (SECRET_SETUP_FIELDS[name]) {
        input.value = "";
        input.placeholder = setup[SECRET_SETUP_FIELDS[name]]
          ? "Gespeichert (leer lassen zum Beibehalten)"
          : "";
      } else if (setup[name] !== undefined) {
        input.value = String(setup[name]);
      }
    }
    state.setupDirty = false;
  }

  // ---- Network / Refresh ----
  function setConnState(mode, label) {
    $("conn-pill").dataset.state = mode;
    $("conn-label").textContent = label;
  }

  async function refresh(manual = false) {
    if (state.busy) return;
    state.busy = true;
    $("refresh-btn").classList.add("spinning");
    $("refresh-btn").disabled = true;

    try {
      const stRes = await fetch("/api/status", {
        cache: "no-store",
        signal: AbortSignal.timeout(8000),
      });
      if (!stRes.ok) throw new Error(`HTTP ${stRes.status}`);
      const statusData = await stRes.json();
      state.status = statusData;
      state.connectedOnce = true;

      if (statusData.version) $("app-version").textContent = `v${statusData.version}`;
      setConnState("ok", "Verbunden");
      $("updated-label").textContent = `Aktualisiert um ${fmtClockNow()}`;
      renderAlerts(statusData.alerts);
      populateSetupForm(false);

      if (!statusData.configured) {
        $("unconfigured-hint").textContent =
          statusData.hint || "Bitte zuerst Pfade und Einstellungen speichern.";
        setView(state.view);
        if (manual) showToast("Uploader noch nicht eingerichtet.", "err");
        return;
      }

      setView(state.view);
      renderOverview();

      const [dashRes, logRes] = await Promise.allSettled([
        fetch("/api/dashboard", { cache: "no-store", signal: AbortSignal.timeout(15000) }),
        fetch("/api/log?lines=200", { cache: "no-store", signal: AbortSignal.timeout(8000) }),
      ]);

      if (dashRes.status === "fulfilled" && dashRes.value.ok) {
        state.report = await dashRes.value.json();
      } else {
        state.report = null;
      }

      if (logRes.status === "fulfilled" && logRes.value.ok) {
        const raw = (await logRes.value.text()).trim();
        state.logs = raw && raw !== "(no log yet)" ? raw.split("\n").reverse() : [];
      } else {
        state.logs = [];
      }

      renderChart();
      renderStorage();
      renderCompanion();
      renderCompanionLink();
      renderIssues();
      renderLogs();
      if (manual) showToast("");
    } catch {
      setConnState("offline", "Offline");
      showToast(
        state.connectedOnce
          ? "Verbindung unterbrochen. Angezeigt wird der letzte bekannte Stand."
          : "Server-API nicht erreichbar.",
        "err"
      );
    } finally {
      state.busy = false;
      $("refresh-btn").classList.remove("spinning");
      $("refresh-btn").disabled = false;
    }
  }

  async function triggerSync(kind) {
    $("sync-menu").open = false;
    const label = kind === "deep" ? "Vollabgleich" : "Synchronisierung";
    if (kind === "deep" && !window.confirm("Vollabgleich auf dem Server einreihen?")) return;
    try {
      const res = await fetch("/api/sync", {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/x-www-form-urlencoded",
        },
        body: new URLSearchParams({ kind }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const body = await res.json().catch(() => ({ message: `${label} eingereiht.` }));
      showToast(body.message || `${label} eingereiht.`, "ok");
      await refresh(false);
    } catch {
      showToast(`${label} konnte nicht gestartet werden.`, "err");
    }
  }

  async function triggerNotifyTest() {
    $("sync-menu").open = false;
    const out = $("notify-test-result");
    if (out) out.textContent = "Sende Testmeldung …";
    try {
      const res = await fetch("/api/notify/test", {
        method: "POST",
        headers: { Accept: "application/json" },
      });
      const body = await res.json();
      const kind = body.ok ? "ok" : "err";
      showToast(body.message || "Testmeldung ausgeführt.", kind);
      if (out) {
        out.textContent = body.message || "";
        out.className = `muted-note ${body.ok ? "feedback-ok" : "feedback-err"}`;
      }
    } catch {
      showToast("Testmeldung fehlgeschlagen (Server nicht erreichbar).", "err");
      if (out) {
        out.textContent = "Server nicht erreichbar.";
        out.className = "muted-note feedback-err";
      }
    }
  }

  async function saveSetup(event) {
    event.preventDefault();
    const feedback = $("setup-feedback");
    const btn = $("btn-setup-save");
    btn.disabled = true;
    feedback.textContent = "Speichere …";
    feedback.className = "muted-note";

    const formData = new URLSearchParams();
    for (const name of SETUP_FIELD_NAMES) {
      const input = $(`f-${name}`);
      if (input) formData.set(name, input.value);
    }

    try {
      const res = await fetch("/api/setup", {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/x-www-form-urlencoded",
        },
        body: formData,
      });
      const body = await res.json();
      if (body.ok) {
        state.setupDirty = false;
        feedback.textContent = body.message || "Gespeichert.";
        feedback.className = "muted-note feedback-ok";
        showToast(body.message || "Einstellungen gespeichert.", "ok");
        await refresh(false);
        populateSetupForm(true);
      } else {
        feedback.textContent = body.message || "Ungültige Eingaben.";
        feedback.className = "muted-note feedback-err";
        showToast(body.message || "Speichern fehlgeschlagen.", "err");
      }
    } catch {
      feedback.textContent = "Speichern fehlgeschlagen (Netzwerkfehler).";
      feedback.className = "muted-note feedback-err";
    } finally {
      btn.disabled = false;
    }
  }

  function exportLogs() {
    const content = state.logs.slice().reverse().join("\n");
    const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "pixel-protokoll.txt";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  // ---- Wire events ----
  function init() {
    applyTheme();
    darkMedia.addEventListener("change", () => applyTheme());
    window.addEventListener("storage", (e) => {
      if (e.key === THEME_KEY) applyTheme();
    });

    $("theme-toggle").addEventListener("click", toggleThemeQuick);
    for (const radio of document.querySelectorAll('input[name="color-scheme"]')) {
      radio.addEventListener("change", () => {
        setStoredTheme(radio.value === "system" ? null : radio.value);
      });
    }

    $("brand-home").addEventListener("click", () => setView("overview"));
    for (const btn of document.querySelectorAll(".nav-btn")) {
      btn.addEventListener("click", () => setView(btn.dataset.view));
    }
    $("goto-setup-btn").addEventListener("click", () => setView("settings"));
    $("btn-all-logs").addEventListener("click", () => {
      state.logQuery = "";
      $("log-search").value = "";
      setView("logs");
    });

    $("refresh-btn").addEventListener("click", () => refresh(true));
    $("toast-close").addEventListener("click", () => showToast(""));

    $("btn-sync-now").addEventListener("click", () => triggerSync("sync"));
    $("btn-sync-deep").addEventListener("click", () => triggerSync("deep"));
    $("btn-notify-test-hero").addEventListener("click", triggerNotifyTest);
    $("btn-notify-test-settings").addEventListener("click", triggerNotifyTest);

    for (const btn of document.querySelectorAll(".cmd-btn")) {
      btn.addEventListener("click", () => sendCompanionCommand(btn.dataset.cmd));
    }

    document.addEventListener("click", (e) => {
      const menu = $("sync-menu");
      if (menu.open && !menu.contains(e.target)) menu.open = false;
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") $("sync-menu").open = false;
    });

    for (const btn of document.querySelectorAll("[data-span]")) {
      btn.addEventListener("click", () => {
        state.chartSpan = Number(btn.dataset.span);
        state.selectedDay = "";
        for (const b of document.querySelectorAll("[data-span]")) {
          b.setAttribute("aria-pressed", b === btn ? "true" : "false");
        }
        renderChart();
      });
    }

    for (const btn of document.querySelectorAll(".issue-filter")) {
      btn.addEventListener("click", () => {
        state.issueFilter = btn.dataset.filter;
        state.issueLimit = 10;
        for (const b of document.querySelectorAll(".issue-filter")) {
          b.setAttribute("aria-pressed", b === btn ? "true" : "false");
        }
        renderIssues();
      });
    }

    $("issues-search").addEventListener("input", (e) => {
      state.issueQuery = e.target.value;
      state.issueLimit = 10;
      renderIssues();
    });
    $("issues-more").addEventListener("click", () => {
      state.issueLimit += 20;
      renderIssues();
    });

    for (const btn of document.querySelectorAll(".log-level-btn")) {
      btn.addEventListener("click", () => {
        state.logLevel = btn.dataset.level;
        for (const b of document.querySelectorAll(".log-level-btn")) {
          b.setAttribute("aria-pressed", b === btn ? "true" : "false");
        }
        renderLogs();
      });
    }
    $("log-search").addEventListener("input", (e) => {
      state.logQuery = e.target.value;
      renderLogs();
    });
    $("btn-export-log").addEventListener("click", exportLogs);

    $("setup-form").addEventListener("input", () => {
      state.setupDirty = true;
    });
    $("setup-form").addEventListener("change", () => {
      state.setupDirty = true;
    });
    $("setup-form").addEventListener("submit", saveSetup);

    refresh(false);
    setInterval(() => refresh(false), 60000);
  }

  init();
})();
