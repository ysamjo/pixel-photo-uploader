"""Dashboard-Daten fuer die Statusseite (nur Python-Stdlib + app-Module).

Bewusst ohne Import von app.server: Der Web-Teil darf dieses Modul laden,
ohne einen Importkreis zu schliessen. Companion-Log-Zeilen werden deshalb
hier analog zu server.companion_lines/compact_companion aufbereitet.
"""
from __future__ import annotations

import csv
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import completed_path
from .companion_link import companion_link_summary, latest_http_storage
from .night_report import RECEIPT_REASON
from .store import load_blocked, load_unverified

STORAGE_STALE_SECONDS = 3600
COMPANION_LOG_NAME = "companion-log.txt"
COMPANION_RECENT_LIMIT = 25
COMPANION_IMPORTANT_LIMIT = 25

BERLIN = ZoneInfo("Europe/Berlin")
_HEARTBEAT = "[LEBENSZEICHEN] WorkManager: Überwachung läuft."
_IMPORTANT_TAGS = ("[FEHLER]", "[PHASE]", "[BEDIENUNGSHILFE]")
_STORAGE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*?"
    r"\[SPEICHER frei=(\d+) gesamt=(\d+)\]")
_COMPANION_TIME = re.compile(r"^\d{4}-\d{2}-\d{2} (\d{2}:\d{2}:\d{2})  (.*)$")


def _now_dt(now: datetime | float | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        return (now.replace(tzinfo=timezone.utc) if now.tzinfo is None
                else now.astimezone(timezone.utc))
    return datetime.fromtimestamp(float(now), tz=timezone.utc)


def _parse_iso(value) -> datetime | None:
    text = str(value or "").strip().replace("Z", "+00:00")
    if not text:
        return None
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None
            else stamp.astimezone(timezone.utc))


def _read_companion_text(control_root) -> str:
    root = str(control_root or "").strip()
    if not root:
        return ""
    try:
        return (Path(root) / COMPANION_LOG_NAME).read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _latest_log_storage(current: datetime, control_root) -> dict | None:
    """Letzte gueltige [SPEICHER]-Messung aus dem Companion-Log."""
    found: tuple[int, int, datetime] | None = None
    for raw in _read_companion_text(control_root).splitlines():
        match = _STORAGE_RE.match(raw)
        if not match:
            continue
        try:
            local = datetime.strptime(
                match.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=BERLIN)
        except ValueError:
            continue
        free = int(match.group(2))
        total = int(match.group(3))
        if total <= 0 or free < 0 or free > total:
            continue
        observed = local.astimezone(timezone.utc)
        if observed > current:
            observed = current
        if found is None or observed >= found[2]:
            found = (free, total, observed)
    if found is None:
        return None
    free, total, observed = found
    age = (current - observed).total_seconds()
    return {
        "free_bytes": free,
        "total_bytes": total,
        "observed_at": observed.isoformat(),
        "observed_epoch_ms": int(observed.timestamp() * 1000),
        "stale": age > STORAGE_STALE_SECONDS,
    }


def latest_pixel_storage(control_root, now: datetime | float | None = None) -> dict | None:
    """Neueste gueltige Speichermessung aus Log oder HTTP-Heartbeat.

    Der Zeitstempel der App ist Berliner Lokalzeit; gespeichert wird UTC,
    nie in die Zukunft (Geraeteuhr darf vorlaufen, wie in alerts.py).
    Ohne HTTP-Heartbeat bleibt allein das Companion-Log die Quelle.
    """
    current = _now_dt(now)
    log_value = _latest_log_storage(current, control_root)
    http_value = latest_http_storage(now=current)
    if log_value is None:
        return http_value
    if http_value is None:
        return log_value
    if int(http_value.get("observed_epoch_ms") or 0) > int(
            log_value.get("observed_epoch_ms") or 0):
        return http_value
    return log_value


def daily_verified_uploads(days: int = 30, path: Path | None = None,
                           now: datetime | float | None = None
                           ) -> tuple[dict[str, int], dict[str, int]]:
    """Bytes und Anzahl echter Rueckbelege je Berliner Kalendertag.

    Nur Zeilen mit Reason == RECEIPT_REASON zaehlen: Duplikate
    ("Identical content already completed") und angenommene Absagen
    ("Assumed completed") sind keine Belege. Tage ohne Buchung bleiben
    als 0 stehen, chronologisch vom aeltesten bis heute.
    """
    current = _now_dt(now)
    today = current.astimezone(BERLIN).date()
    try:
        span = int(days)
    except (TypeError, ValueError):
        span = 30
    bytes_by_day: dict[str, int] = {}
    count_by_day: dict[str, int] = {}
    if span <= 0:
        return bytes_by_day, count_by_day
    start = today - timedelta(days=span - 1)
    for offset in range(span):
        key = (start + timedelta(days=offset)).isoformat()
        bytes_by_day[key] = 0
        count_by_day[key] = 0
    ledger = Path(path) if path is not None else completed_path()
    try:
        with ledger.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if str(row.get("Reason", "")) != RECEIPT_REASON:
                    continue
                stamp = _parse_iso(row.get("CompletedUtc"))
                if stamp is None:
                    continue
                key = stamp.astimezone(BERLIN).date().isoformat()
                if key not in bytes_by_day:
                    continue
                try:
                    size = max(0, int(str(row.get("Size", "") or 0)))
                except (TypeError, ValueError):
                    size = 0
                bytes_by_day[key] += size
                count_by_day[key] += 1
    except (OSError, UnicodeDecodeError, csv.Error):
        pass
    return bytes_by_day, count_by_day


def _int_field(row: dict, key: str) -> int:
    try:
        return max(0, int(str(row.get(key, "") or 0)))
    except (TypeError, ValueError):
        return 0


def problem_files(blocked_file: Path | None = None,
                  unverified_file: Path | None = None) -> list[dict]:
    """Blockierte und unbestaetigte Dateien fuer die Statusseite.

    Blockiert zuerst (neueste BlockedUtc zuerst), danach Unbestaetigt
    (fruehestes RetryAfterUtc zuerst, bei Gleichstand nach Pfad).
    """
    blocked: list[tuple[datetime, dict]] = []
    try:
        blocked_rows = load_blocked(Path(blocked_file) if blocked_file else None)
    except (OSError, UnicodeDecodeError, csv.Error):
        blocked_rows = []
    for row in blocked_rows:
        stamp = _parse_iso(row.get("BlockedUtc"))
        blocked.append((stamp or datetime.min.replace(tzinfo=timezone.utc), {
            "status": "Blockiert",
            "path": str(row.get("RelativePath", "")),
            "reason": str(row.get("Reason", "")),
            "retry": "",
            "since": str(row.get("BlockedUtc", "") or ""),
            "size": _int_field(row, "Size"),
            "attempts": 0,
        }))
    blocked.sort(key=lambda item: item[0], reverse=True)

    unverified: list[tuple[datetime, str, dict]] = []
    try:
        unverified_rows = load_unverified(Path(unverified_file) if unverified_file else None)
    except (OSError, UnicodeDecodeError, csv.Error):
        unverified_rows = []
    for row in unverified_rows:
        stamp = _parse_iso(row.get("RetryAfterUtc"))
        path_text = str(row.get("RelativePath", ""))
        unverified.append((stamp or datetime.max.replace(tzinfo=timezone.utc),
                           path_text, {
            "status": "Unbestätigt",
            "path": path_text,
            "reason": str(row.get("Reason", "")),
            "retry": str(row.get("RetryAfterUtc", "") or ""),
            "since": str(row.get("FirstUnverifiedUtc", "") or ""),
            "size": _int_field(row, "Size"),
            "attempts": _int_field(row, "Attempts"),
        }))
    unverified.sort(key=lambda item: (item[0], item[1]))

    return ([entry for _, entry in blocked]
            + [entry for _, _, entry in unverified])


def _companion_lines(control_root) -> list[str]:
    lines = _read_companion_text(control_root).splitlines()
    return [line for line in lines
            if _HEARTBEAT not in line or "aber Bedienungshilfe fehlt" in line]


def _companion_line(clock: str, text: str, count: int) -> str:
    head = f"{clock}  " if clock else ""
    tail = f"  (x {count})" if count > 1 else ""
    return f"{head}{text}{tail}"


def _compact_companion(lines) -> list[str]:
    result: list[str] = []
    previous = None
    clock = ""
    count = 0
    for raw in lines:
        match = _COMPANION_TIME.match(raw)
        text = match.group(2) if match else raw
        line_clock = match.group(1) if match else ""
        if text == previous:
            count += 1
            continue
        if previous is not None:
            result.append(_companion_line(clock, previous, count))
        previous, clock, count = text, line_clock, 1
    if previous is not None:
        result.append(_companion_line(clock, previous, count))
    return result


def companion_report(control_root) -> dict:
    """Letzte Companion-Zeilen fuer die Anzeige, Routine-Herzschlaege gefiltert."""
    lines = _companion_lines(control_root)
    important = [line for line in lines
                 if any(tag in line for tag in _IMPORTANT_TAGS)]
    return {
        "recent": _compact_companion(lines[-COMPANION_RECENT_LIMIT:]),
        "important": _compact_companion(important[-COMPANION_IMPORTANT_LIMIT:]),
    }


def dashboard_report(cfg: dict, now: datetime | float | None = None) -> dict:
    """Sammelbericht fuer die Statusseite (nur lesend, ohne Netzwerk)."""
    current = _now_dt(now)
    bytes_by_day, count_by_day = daily_verified_uploads(now=current)
    return {
        "days": bytes_by_day,
        "days_count": count_by_day,
        "storage": latest_pixel_storage(cfg.get("ControlRoot"), now=current),
        "issues": problem_files(),
        "companion": companion_report(cfg.get("ControlRoot")),
        "companion_link": companion_link_summary(now=current),
    }
