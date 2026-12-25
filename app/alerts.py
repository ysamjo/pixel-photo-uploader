"""Stillstands-Warnungen: Zustand, Erkennung und Versand (nur Python-Stdlib).

Der Zustand liegt atomar unter alert_state_path(). Jeder Alarmtyp hat eine
eigene Aktiv-/Sendehistorie, damit eine Entwarnung und Erinnerungen unabhaengig
voneinander laufen. Versandt wird nur, wenn NotifyUrl gesetzt ist. Neben den
Stillstands-/Waechter-Alarmen erkennt der Check auch einen manuellen
Reset-beduerftigen Companion-Fehler (``[FEHLER]`` im control-/companion-log.txt
ohne automatischen Rueckweg) und einen Ausfall der Bedienungshilfe
(``[BEDIENUNGSHILFE]``-Zeilen ohne erneute Verbindung, seit Companion 1.2.18).
"""
from __future__ import annotations

import csv
import json
import urllib.request
from datetime import datetime, timedelta, timezone
from email.header import Header
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from . import (DEFAULT_ALERT_REPEAT_HOURS, DEFAULT_ALERT_STALL_HOURS,
               MAX_ALERT_REPEAT_HOURS, MAX_ALERT_STALL_HOURS,
               MAX_BATCH_GIB, MIN_ALERT_REPEAT_HOURS, MIN_ALERT_STALL_HOURS,
               MIN_BATCH_GIB, alert_state_path, completed_path, state_root)
from .companion_link import latest_http_seen
from .util import batch_capacity_bytes, clamp, write_log

ALERT_KINDS = ("pixel_offline", "watchdog_alert", "upload_stall",
               "companion_error", "accessibility_error", "watcher_error",
               "pixel_storage_low")
LABELS = {
    "pixel_offline": "Pixel nicht erreichbar",
    "watchdog_alert": "Google-Fotos-Wächter meldet Alarm",
    "upload_stall": "Upload-Stillstand",
    "companion_error": "App braucht manuellen Reset",
    "accessibility_error": "Bedienungshilfe ausgefallen",
    "watcher_error": "Watcher-Fehler",
    "pixel_storage_low": "Wenig Speicher auf dem Pixel",
}
RETRY_AFTER_ERROR = timedelta(minutes=15)
WATCHDOG_FRESH_SECONDS = 150
STORAGE_HOLD_STALE_SECONDS = 6 * 3600
TITLE = "Pixel Photo Uploader"

# Datei-Caches nach (Pfad, mtime_ns, size), damit 180k-Eintraege-CSVs nicht
# im 60-s-Takt unnoetig komplett geparst werden.
_RECEIPT_CACHE: dict[tuple[str, int, int], datetime | None] = {}
_OPEN_WORK_CACHE: dict[tuple, bool] = {}


def _file_sig(path: Path) -> tuple[str, int, int]:
    try:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(path), -1, -1)


def _now_dt(now: datetime | float | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        return (now.replace(tzinfo=timezone.utc) if now.tzinfo is None
                else now.astimezone(timezone.utc))
    return datetime.fromtimestamp(float(now), tz=timezone.utc)


def _parse(value) -> datetime | None:
    text = str(value or "").strip().replace("Z", "+00:00")
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None
            else stamp.astimezone(timezone.utc))


def _blank_entry() -> dict:
    return {"active": False, "since": None, "last_sent": None,
            "last_error": None, "last_attempt": None, "message": ""}


def _load_state() -> dict:
    state: dict = {"alerts": {}, "offline_since": None,
                   "work_waiting_since": None, "last_receipt_at": None}
    try:
        raw = json.loads(alert_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return state
    if not isinstance(raw, dict):
        return state
    state.update({k: v for k, v in raw.items() if k != "alerts"})
    saved = raw.get("alerts")
    if isinstance(saved, dict):
        for kind in ALERT_KINDS:
            item = saved.get(kind)
            if isinstance(item, dict):
                entry = _blank_entry()
                entry.update({k: v for k, v in item.items() if k in entry})
                state["alerts"][kind] = entry
    return state


def _save_state(state: dict) -> None:
    path = alert_state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n",
                       encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        write_log(f"Alert-Zustand konnte nicht gespeichert werden: {exc}", "WARN")


def _hours(cfg: dict, key: str, default: float, minimum: float, maximum: float) -> float:
    try:
        return clamp(float(cfg.get(key, default)), minimum, maximum)
    except (TypeError, ValueError):
        return float(default)


def _watchdog(now: datetime) -> dict:
    # Gleicher Frischheitswert wie in server.watchdog_status(); kein Import von
    # server, damit der Web-Teil alerts laden kann, ohne einen Kreis zu schliessen.
    path = state_root() / "photos-watchdog" / "photos-watchdog-status.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"state": "unavailable", "message": ""}
        observed = float(data.get("observedAt", 0))
        if now.timestamp() - observed > WATCHDOG_FRESH_SECONDS:
            return {"state": "stale", "message": "Der Waechter meldet sich nicht mehr."}
        return {"state": str(data.get("state", "unavailable")),
                "message": str(data.get("message", ""))}
    except (OSError, ValueError, TypeError):
        return {"state": "unavailable", "message": ""}


def _companion_mtime(cfg: dict) -> datetime | None:
    root = str(cfg.get("ControlRoot", "") or "").strip()
    if not root:
        return None
    try:
        stamp = (Path(root) / "companion-log.txt").stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(stamp, tz=timezone.utc)


# Spiegel von RecoveryPolicy.retryable()==False: genau diese FEHLER heilt die App
# nicht selbst, sie brauchen einen manuellen Reset. Die Marker muessen mit den
# deutschen Meldungen in AppState.phase(...) und RecoveryPolicy.retryable()
# uebereinstimmen (Android-Seite ist hier die maassgebliche Quelle).
_AUTO_RECOVER_MARKERS = (
    "überwachungsfehler:",
    "google fotos meldet einen sicherungsfehler",
    "google fotos zeigt seit 30 minuten",
    "stagniert",
    "freigabe-knopf",
    "rückbeleg konnte nicht geschrieben",
    "nicht als rückbeleg übergeben",
)


def _needs_manual_reset(detail: str) -> bool:
    """True, wenn der Companion-Fehler keinen automatischen Rueckweg hat."""
    text = (detail or "").lower()
    if any(marker in text for marker in _AUTO_RECOVER_MARKERS):
        return False
    if "automatik bleibt angehalten" in text and "fehler zurücksetzen" in text:
        return False
    return True


def _companion_lines(cfg: dict) -> list[tuple[str, str, str]]:
    """Zeilen der control-/companion-log.txt als (Zeitstempel, Tag, Detail)."""
    root = str(cfg.get("ControlRoot", "") or "").strip()
    if not root:
        return []
    try:
        text = (Path(root) / "companion-log.txt").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return []
    lines: list[tuple[str, str, str]] = []
    for raw in text.splitlines():
        if len(raw) < 19:
            continue
        ts, body = raw[:19], raw[19:].strip()
        tag = ""
        detail = body
        if body.startswith("[FEHLER] "):
            tag, detail = "[FEHLER] ", body[len("[FEHLER] "):]
        elif body.startswith("[PHASE] "):
            tag, detail = "[PHASE] ", body[len("[PHASE] "):]
        elif body.startswith("[BEDIENUNGSHILFE] "):
            tag, detail = "[BEDIENUNGSHILFE] ", body[len("[BEDIENUNGSHILFE] "):]
        lines.append((ts, tag, detail))
    return lines


def _companion_error(cfg: dict, now: datetime) -> tuple[datetime, str] | None:
    """Aktiver Companion-Fehler ohne automatischen Rueckweg -> (Beginn, Nachricht).

    Die App schreibt beim Eintritt in Phase ERROR eine Zeile ``[FEHLER] <detail>``
    und beim Verlassen (auch automatisch) eine ``[PHASE]``-Zeile. Liegt hinter dem
    letzten ``[FEHLER]`` keine ``[PHASE]``-Zeile, steckt die App dort fest. Nur wenn
    der Fehler laut RecoveryPolicy.retryable() keinen Rueckweg hat, braucht es den
    manuellen Reset und damit einen Alarm.
    """
    lines = _companion_lines(cfg)
    last_fehler = -1
    for i, (_, tag, _) in enumerate(lines):
        if tag == "[FEHLER] ":
            last_fehler = i
    if last_fehler < 0:
        return None
    for i in range(last_fehler + 1, len(lines)):
        if lines[i][1] == "[PHASE] ":
            return None  # Fehler wurde durch einen Phasenwechsel verlassen.
    detail = lines[last_fehler][2]
    if not _needs_manual_reset(detail):
        return None
    since = _parse(lines[last_fehler][0]) or now
    if since > now:
        # Geräte-Zeitstempel der App ist lokal, nicht UTC: nie in die Zukunft zeigen.
        since = now
    hours = (now - since).total_seconds() / 3600
    message = (f"App braucht manuellen Reset: {detail} "
               f"(seit {hours:.0f} h in Phase FEHLER ohne automatischen Rückweg).")
    return since, message


# Praefixe der [BEDIENUNGSHILFE]-Zeilen aus PhotosAccessibilityService
# (Companion 1.2.18): Probleme sind Unterbrechung, Ende des Dienstes und
# Ausnahmen im Poll/Ereignispfad; Erholung ist die (erneute) Verbindung bzw.
# ein wieder fehlerfrei laufender Poll.
_ACCESSIBILITY_PROBLEM_PREFIXES = (
    "Bedienungshilfe wurde unterbrochen",
    "Bedienungshilfe beendet",
    "Fehler in ",
)
_ACCESSIBILITY_RECOVERY_PREFIXES = (
    "Bedienungshilfe verbunden",
    "Bedienungshilfe arbeitet wieder",
)


def _accessibility_error(cfg: dict, now: datetime) -> tuple[datetime, str] | None:
    """Ausgefallene Bedienungshilfe -> (Beginn, Nachricht).

    Die App schreibt seit 1.2.18 jeden Bedienungshilfen-Fehler als
    ``[BEDIENUNGSHILFE] ...`` in die gespiegelte control-/companion-log.txt
    (onInterrupt/onDestroy und Ausnahmen im 5-s-Poll, der frueher sang- und
    klanglos starb). Liegt hinter dem letzten Problem keine Erholungszeile
    (``verbunden``/``arbeitet wieder``), ist der Dienst weg — z. B. in den
    Android-Einstellungen deaktiviert. Der WorkManager-Herzschlag schreibt
    derweil weiter, sodass ``pixel_offline`` dann nicht mehr greift und
    dieser Alarm die Ursache benennt.
    """
    lines = _companion_lines(cfg)
    last_problem = -1
    last_recovery = -1
    for i, (_, tag, detail) in enumerate(lines):
        if tag != "[BEDIENUNGSHILFE] ":
            continue
        if detail.startswith(_ACCESSIBILITY_PROBLEM_PREFIXES):
            last_problem = i
        elif detail.startswith(_ACCESSIBILITY_RECOVERY_PREFIXES):
            last_recovery = i
    if last_problem < 0 or last_problem < last_recovery:
        return None
    since = _parse(lines[last_problem][0]) or now
    if since > now:
        # Geräte-Zeitstempel der App ist lokal, nicht UTC: nie in die Zukunft zeigen.
        since = now
    hours = (now - since).total_seconds() / 3600
    message = (f"Bedienungshilfe ausgefallen: {lines[last_problem][2]} "
               f"(seit {hours:.0f} h ohne erneute Verbindung). "
               "Am Pixel die Bedienungshilfe für Pixel Photo Companion prüfen.")
    return since, message


def _last_verified_receipt(cfg: dict) -> datetime | None:
    """Letzter echter Android-Beleg: Ledger-Zeile oder Rueckbelegdatei."""
    from .night_report import RECEIPT_REASON

    stamps: list[datetime] = []
    comp_file = completed_path()
    sig = _file_sig(comp_file)
    if sig in _RECEIPT_CACHE:
        cached = _RECEIPT_CACHE[sig]
        if cached is not None:
            stamps.append(cached)
    else:
        ledger_max: datetime | None = None
        try:
            with comp_file.open(newline="", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    if str(row.get("Reason", "")) != RECEIPT_REASON:
                        continue
                    stamp = _parse(row.get("CompletedUtc"))
                    if stamp and (ledger_max is None or stamp > ledger_max):
                        ledger_max = stamp
        except (OSError, ValueError):
            pass
        _RECEIPT_CACHE.clear()
        _RECEIPT_CACHE[sig] = ledger_max
        if ledger_max is not None:
            stamps.append(ledger_max)
    root = str(cfg.get("ControlRoot", "") or "").strip()
    if root:
        try:
            for path in Path(root).glob("receipt-*.json"):
                stamps.append(datetime.fromtimestamp(path.stat().st_mtime,
                                                     tz=timezone.utc))
        except OSError:
            pass
    return max(stamps) if stamps else None


def _has_open_stable_work() -> bool:
    """Prueft mit Datei-Signatur-Cache, ob noch stabile Katalogdateien offen sind."""
    from . import blocked_path, catalog_path, unverified_path
    from .store import (blocked_fingerprints, load_catalog, load_completion_sets,
                        unverified_fingerprints)

    sig = (_file_sig(catalog_path()), _file_sig(completed_path()),
           _file_sig(blocked_path()), _file_sig(unverified_path()))
    if sig in _OPEN_WORK_CACHE:
        return _OPEN_WORK_CACHE[sig]
    fps, _ = load_completion_sets()
    blocked = blocked_fingerprints()
    unverified = unverified_fingerprints()
    has_open = any(
        str(e.get("Stable")) == "True"
        and str(e.get("Fingerprint", "")).lower() not in fps
        and str(e.get("Fingerprint", "")).lower() not in blocked
        and str(e.get("Fingerprint", "")).lower() not in unverified
        for e in load_catalog()
    )
    _OPEN_WORK_CACHE.clear()
    _OPEN_WORK_CACHE[sig] = has_open
    return has_open


def _work_waiting_since(staged: list[dict], due: list[dict],
                        now: datetime) -> datetime:
    stamps = [now]
    for entry in staged:
        stamp = _parse(entry.get("StagedUtc"))
        if stamp:
            stamps.append(stamp)
    for entry in due:
        stamp = _parse(entry.get("FirstUnverifiedUtc"))
        if stamp:
            stamps.append(stamp)
    return min(stamps)


def _detect(cfg: dict, now: datetime, failures: int, state: dict,
            stall_h: float) -> dict[str, tuple[datetime, str]]:
    """Findet aktive Stoerungen: kind -> (Beginn, Nachricht)."""
    found: dict[str, tuple[datetime, str]] = {}
    watchdog = _watchdog(now)
    wd_state = watchdog["state"]

    is_http = str(cfg.get("TransportMode", "App")).strip() == "HTTP"
    if wd_state in ("offline", "stale"):
        logged = _companion_mtime(cfg)
        # Ein HTTP-Heartbeat ist ein ebenso echtes Lebenszeichen wie eine Zeile im
        # Companion-Log: haengt Resilio oder ADB, darf das Pixel nicht als weg gelten.
        seen = latest_http_seen(now=now)
        if seen and (logged is None or seen > logged):
            logged = seen
        if logged and logged > now:
            logged = now
        if logged and (now - logged).total_seconds() / 3600 < stall_h:
            # Frisches Companion-Log belegt, dass das Pixel per Resilio aktiv ist
            # (z. B. nach DHCP-IP-Wechsel oder gestopptem Watchdog-Container).
            state["offline_since"] = None
        else:
            since = _parse(state.get("offline_since")) or now
            # Ein Pixel, das seit Tagen schweigt, soll sofort gemeldet werden: die
            # letzte Zeile des Companion-Logs ist der juengste Lebensbeweis.
            if logged and logged < since:
                since = logged
            if since > now:
                since = now
            state["offline_since"] = since.isoformat()
            hours = (now - since).total_seconds() / 3600
            if hours >= stall_h:
                if wd_state == "stale":
                    msg = (f"Google-Fotos-Wächter meldet sich nicht mehr und vom Pixel "
                           f"kam seit {hours:.0f} h kein Lebenszeichen. Container und Pixel prüfen.")
                elif is_http:
                    msg = (f"Wächter kann das Gerät nicht messen (ADB). Pixel wirklich weg: "
                           f"seit {hours:.0f} h kein HTTP-Lebenszeichen. "
                           "Kabel/Strom, Companion-App und WLAN am Pixel prüfen.")
                else:
                    # wd_state "offline" heisst nur: ADB-Port 5555 ist zu, der Wächter
                    # kann das Gerät nicht messen. Dass das Pixel wirklich weg ist, belegt
                    # erst das fehlende Resilio-Lebenszeichen. Die alte Formulierung
                    # „Verbindung, Strom und Freigabe prüfen" hat bei einem reinen
                    # ADB-Ausfall in die falsche Richtung geführt.
                    msg = (f"Wächter kann das Gerät nicht messen (ADB). Pixel wirklich weg: "
                           f"seit {hours:.0f} h kein Resilio-Lebenszeichen. "
                           "Kabel/Strom und WLAN-Debugging (ADB) am Pixel prüfen.")
                found["pixel_offline"] = (since, msg)
    else:
        state["offline_since"] = None

    if wd_state == "alert":
        detail = watchdog["message"] or "Google Fotos bleibt ohne Fortschritt."
        found["watchdog_alert"] = (
            now, f"Google-Fotos-Wächter meldet: {detail} Am Gerät prüfen.",
        )

    from .store import due_unverified, load_staged

    staged = load_staged()
    due = due_unverified(now=now)
    has_work = bool(staged or due) or _has_open_stable_work()
    if has_work:
        candidate = _work_waiting_since(staged, due, now)
        known = _parse(state.get("work_waiting_since"))
        since = min(known, candidate) if known else candidate
        state["work_waiting_since"] = since.isoformat()
        receipt = _last_verified_receipt(cfg)
        saved_receipt = _parse(state.get("last_receipt_at"))
        if receipt and saved_receipt:
            receipt = max(receipt, saved_receipt)
        elif not receipt:
            receipt = saved_receipt
        if receipt and receipt > now:
            receipt = now
        if receipt:
            state["last_receipt_at"] = receipt.isoformat()
        # Ohne ever gemessenen Beleg beginnt die Ruhezeit mit der ersten
        # wartenden Arbeit; reines Warten darf nicht ewig unterdrueckt werden.
        quiet_since = receipt or since
        wait_h = (now - since).total_seconds() / 3600
        quiet_h = (now - quiet_since).total_seconds() / 3600
        if wait_h >= stall_h and quiet_h >= stall_h:
            found["upload_stall"] = (
                since,
                f"Stillstand: Seit {wait_h:.0f} h wartet Arbeit, aber seit "
                f"{quiet_h:.0f} h kam kein bestätigter Rückbeleg vom Pixel.",
            )
    else:
        state["work_waiting_since"] = None

    if failures >= 3:
        found["watcher_error"] = (
            now, f"Watcher meldet {failures} aufeinanderfolgende Fehler; "
                 "bitte die letzten Meldungen prüfen.",
        )

    companion_err = _companion_error(cfg, now)
    if companion_err is not None:
        found["companion_error"] = companion_err

    accessibility_err = _accessibility_error(cfg, now)
    if accessibility_err is not None:
        found["accessibility_error"] = accessibility_err

    from .batches import batch_gib_clamped
    from .dashboard import latest_pixel_storage

    storage = latest_pixel_storage(cfg.get("ControlRoot"), now=now)
    if storage:
        batch_gib = batch_gib_clamped(cfg)
        capacity = batch_capacity_bytes(batch_gib, MIN_BATCH_GIB, MAX_BATCH_GIB)
        was_low = bool((state.get("alerts") or {}).get("pixel_storage_low", {}).get("active"))
        observed_dt = datetime.fromtimestamp(storage["observed_epoch_ms"] / 1000, tz=timezone.utc)
        age_seconds = max(0.0, (now - observed_dt).total_seconds())
        # Neu ausloesen nur mit frischer Messung; bereits aktiven Alarm im Doze
        # erst nach 6 h Messluecke oder nach frischer Entwarnung aufheben (kein Flapping).
        usable = (not storage["stale"]) or (was_low and age_seconds <= STORAGE_HOLD_STALE_SECONDS)
        if usable and storage["free_bytes"] < capacity:
            free_gib = storage["free_bytes"] / 1024**3
            total_gib = storage["total_bytes"] / 1024**3
            storage_hint = ("Speicher oder App-Cache am Pixel prüfen."
                            if is_http else
                            "Resilio-Papierkorb oder Speicher am Pixel prüfen.")
            found["pixel_storage_low"] = (
                observed_dt,
                f"Wenig Speicher auf dem Pixel: nur {free_gib:.2f} GiB von "
                f"{total_gib:.2f} GiB frei (Batchgröße: {batch_gib:g} GiB). "
                f"{storage_hint}",
            )
    return found


def _error_cooldown(entry: dict, now: datetime) -> bool:
    if not entry.get("last_error"):
        return False
    attempted = _parse(entry.get("last_attempt"))
    return bool(attempted and now - attempted < RETRY_AFTER_ERROR)


def _deliver(url: str, token: str, title: str, message: str, kind: str,
             priority: str = "high", tags: str = "warning",
             urlopen=None) -> tuple[bool, str]:
    return send_notification(url, title, message, token=token, priority=priority,
                             tags=tags, kind=kind, urlopen=urlopen)


def evaluate_and_notify(cfg: dict, *, consecutive_failures: int = 0,
                        now: datetime | None = None, urlopen=None) -> dict:
    """Aktuelle Stoerungen pruefen, Alarme/Entwarnungen senden, Zustand sichern."""
    current = _now_dt(now)
    state = _load_state()
    stall_h = _hours(cfg, "AlertStallHours", DEFAULT_ALERT_STALL_HOURS,
                     MIN_ALERT_STALL_HOURS, MAX_ALERT_STALL_HOURS)
    repeat_h = _hours(cfg, "AlertRepeatHours", DEFAULT_ALERT_REPEAT_HOURS,
                      MIN_ALERT_REPEAT_HOURS, MAX_ALERT_REPEAT_HOURS)
    url = str(cfg.get("NotifyUrl", "") or "").strip()
    token = str(cfg.get("NotifyToken", "") or "").strip()
    found = _detect(cfg, current, int(consecutive_failures or 0), state, stall_h)
    sent: list[str] = []
    cleared: list[str] = []

    for kind in ALERT_KINDS:
        entry = state["alerts"].setdefault(kind, _blank_entry())
        hit = found.get(kind)
        if hit is None:
            if entry.get("active") and entry.get("last_sent"):
                ok, err = _deliver(url, token, f"{TITLE}: Entwarnung",
                                   f"Entwarnung: {LABELS[kind]} behoben.",
                                   "clear", priority="default",
                                   tags="white_check_mark",
                                   urlopen=urlopen) if url else (True, "")
                if ok:
                    entry.update(active=False, since=None,
                                 last_sent=current.isoformat(),
                                 last_error=None, last_attempt=None,
                                 message="")
                    cleared.append(kind)
                    write_log(f"Entwarnung '{kind}' gesendet.", "WARN")
                else:
                    entry.update(last_error=err, last_attempt=current.isoformat())
                    write_log(f"Entwarnung '{kind}' konnte nicht gesendet "
                              f"werden: {err}", "WARN")
            else:
                entry.update(active=False, since=None, last_error=None,
                             last_attempt=None, message="")
            continue

        since, message = hit
        was_active = bool(entry.get("active"))
        if not was_active:
            entry.update(active=True, since=since.isoformat(), last_sent=None,
                         last_error=None, last_attempt=None, message=message)
            due = True
        else:
            entry["message"] = message
            last_sent = _parse(entry.get("last_sent"))
            if last_sent is None:
                due = True
            elif repeat_h <= 0:
                due = False  # 0 heisst: erst nach Entwarnung wieder senden
            else:
                due = (current - last_sent).total_seconds() >= repeat_h * 3600
        if not due or _error_cooldown(entry, current) or not url:
            continue
        ok, err = _deliver(url, token, f"{TITLE}: Warnung", message, kind,
                           urlopen=urlopen)
        if ok:
            entry.update(last_sent=current.isoformat(), last_error=None,
                         last_attempt=None, message=message)
            sent.append(kind)
            write_log(f"Alarm '{kind}' gesendet: {message}", "WARN")
        else:
            entry.update(last_error=err, last_attempt=current.isoformat())
            write_log(f"Alarm '{kind}' konnte nicht gesendet werden: {err}",
                      "WARN")

    _save_state(state)
    summary = alert_summary(cfg)
    summary.update({"sent": sent, "cleared": cleared, "alerts": state["alerts"]})
    return summary


def alert_summary(cfg: dict | None = None) -> dict:
    """Kompakte Uebersicht fuer Web-UI und API (liest nur, sendet nichts)."""
    if cfg is None:
        try:
            from .config import load_config
            cfg = load_config()
        except (OSError, ValueError):
            cfg = {}
    state = _load_state()
    entries = state.get("alerts", {})
    active = [kind for kind in ALERT_KINDS if entries.get(kind, {}).get("active")]
    stamps = [_parse(item.get("last_sent")) for kind in ALERT_KINDS
              for item in [entries.get(kind, {})] if item.get("last_sent")]
    stamps = [s for s in stamps if s]
    errors = [str(entries[kind].get("last_error"))
              for kind in ALERT_KINDS if entries.get(kind, {}).get("last_error")]
    details = {
        kind: {key: entries.get(kind, {}).get(key)
               for key in ("active", "since", "last_sent", "last_error", "message")}
        for kind in ALERT_KINDS
    }
    return {
        "configured": bool(str((cfg or {}).get("NotifyUrl", "") or "").strip()),
        "active_count": len(active),
        "active": active,
        "last_sent": max(stamps).isoformat() if stamps else None,
        "last_error": errors[-1] if errors else None,
        "details": details,
    }


def _header_title(title: str) -> str:
    """HTTP-Header duerfen nur ASCII enthalten (sonst UnicodeEncodeError)."""
    try:
        title.encode("ascii")
        return title
    except UnicodeEncodeError:
        return Header(title, "utf-8").encode()


def _build_request(url: str, title: str, message: str, *, token: str,
                   priority: str, tags: str, kind: str):
    """Ziel erkennen und einen urllib-Request mit UTF-8-Body bauen."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = parts.path.lower()
    query = parts.query.lower()
    params = parse_qs(parts.query, keep_blank_values=True)

    if host == "api.telegram.org" and "/sendmessage" in path:
        chat_id = params.pop("chat_id", [""])[0]
        clean = urlunsplit((parts.scheme, parts.netloc, parts.path,
                            urlencode(params, doseq=True), ""))
        data = json.dumps({"chat_id": chat_id, "text": f"{title}\n{message}"},
                          ensure_ascii=False).encode("utf-8")
        return urllib.request.Request(
            clean, data=data, headers={"Content-Type": "application/json"},
            method="POST")
    if (("discord.com" in host and "/api/webhooks/" in path)
            or "hooks.slack.com" in host or "/api/webhook/" in path
            or "format=json" in query):
        payload = {
            "title": title, "message": message,
            "text": f"{title}\n{message}",
            "content": f"**{title}**\n{message}",
            "kind": kind, "priority": priority,
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return urllib.request.Request(url, data=data, headers=headers,
                                      method="POST")
    data = message.encode("utf-8")
    headers = {"Title": _header_title(title), "Priority": str(priority),
               "Tags": str(tags), "Content-Type": "text/plain; charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, data=data, headers=headers,
                                  method="POST")


def send_notification(url: str, title: str, message: str, *, token: str = "",
                      priority: str = "high", tags: str = "warning",
                      kind: str = "alert", timeout: float = 15,
                      urlopen=None) -> tuple[bool, str]:
    """Ein Kanal, vier Ziele: Telegram, Discord/Slack/HA-JSON, ntfy/generisch."""
    opener = urlopen or urllib.request.urlopen
    try:
        request = _build_request(url, title, message, token=token,
                                 priority=priority, tags=tags, kind=kind)
        response = opener(request, timeout=timeout)
        close = getattr(response, "close", None)
        if callable(close):
            close()
        status = getattr(response, "status", None)
        if status is None:
            getcode = getattr(response, "getcode", None)
            status = getcode() if callable(getcode) else None
        if status is not None and int(status) >= 400:
            return False, f"HTTP {status}"
        return True, ""
    except Exception as exc:  # never break the watcher because a service is down
        return False, str(exc)


def notify_hang(phase: str, age_seconds: float, *, urlopen=None) -> None:
    """Best-effort Push direkt vor dem Selbst-Neustart bei einem Watcher-Haenger."""
    try:
        from .config import load_config
        cfg = load_config()
    except Exception:
        return
    url = str(cfg.get("NotifyUrl", "") or "").strip()
    if not url:
        return
    token = str(cfg.get("NotifyToken", "") or "").strip()
    send_notification(
        url, f"{TITLE}: Warnung",
        f"Watcher hing in Phase '{phase}' fuer {age_seconds:.0f} s ohne Fortschritt "
        "und startet sich neu.",
        token=token, kind="watcher_error", timeout=5, urlopen=urlopen)


def send_test_notification(cfg: dict, *, urlopen=None) -> tuple[bool, str]:
    """Manueller Test aus der Web-UI; aendert keinen Alarmzustand."""
    url = str(cfg.get("NotifyUrl", "") or "").strip()
    if not url:
        return False, "Keine Benachrichtigungs-URL konfiguriert."
    token = str(cfg.get("NotifyToken", "") or "").strip()
    return send_notification(
        url, f"{TITLE}: Testmeldung",
        "Testmeldung des Pixel Photo Uploaders. Benachrichtigungen sind eingerichtet.",
        token=token, priority="default", tags="bell", kind="test", urlopen=urlopen)
