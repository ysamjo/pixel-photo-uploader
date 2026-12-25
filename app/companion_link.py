"""HTTP-Anbindung des Companions: Lebenszeichen, Befehle, Speichermessung.

Der Companion kann sein Lebenszeichen auch per HTTP abgeben, statt nur ueber
Resilio eine Datei in ``control/`` abzulegen. Dieses Modul nimmt den Heartbeat
entgegen, verwahrt die letzten Befehle und beantwortet sie beim naechsten
Abholen. Alles liegt atomar unter :func:`app.companion_link_path`.

Nur Python-Stdlib und app-Module: kein Import von ``app.server``.
"""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import companion_link_path

ONLINE_SECONDS = 180
COMMAND_TTL_SECONDS = 900
MAX_HISTORY = 20
MAX_LOG_LINES = 40
ALLOWED_COMMANDS = {
    "diagnose": "Diagnose abrufen",
    "pull_now": "Batches jetzt abrufen",
    "clear_archive": "Resilio-Papierkorb leeren",
    "restart_photos": "Google Fotos neu starten",
    "reset_error": "Fehler zurücksetzen",
}
STORAGE_STALE_SECONDS = 3600
SUMMARY_COMMAND_LIMIT = 10
TEXT_LIMIT = 400
LOG_LINE_LIMIT = 300
RESULT_LIMIT = 800
_OPEN_STATUSES = ("pending", "dispatched")

_LOCK = threading.Lock()


# --------------------------------------------------------------------------
# Hilfen
# --------------------------------------------------------------------------
def _utc(now: datetime | float | None = None) -> datetime:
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


def _text(value, limit: int = TEXT_LIMIT) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return ""
    return value.strip()[:limit]


def _flag(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "ja", "on")
    return bool(value)


def _int(value, minimum: int | None = None, maximum: int | None = None,
         default: int | None = None) -> int | None:
    """Defensiv: alles Unbrauchbare faellt auf ``default`` zurueck."""
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    if minimum is not None and number < minimum:
        return default
    if maximum is not None and number > maximum:
        return default
    return number


def _log_tail(value) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    lines = [_text(line, LOG_LINE_LIMIT) for line in value]
    return [line for line in lines if line][-MAX_LOG_LINES:]


def _load_state(path: Path | None = None) -> dict:
    target = path or companion_link_path()
    try:
        raw = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"last_heartbeat": None, "commands": []}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {"last_heartbeat": None, "commands": []}
    if not isinstance(data, dict):
        return {"last_heartbeat": None, "commands": []}
    heartbeat = data.get("last_heartbeat")
    commands = data.get("commands")
    return {
        "last_heartbeat": heartbeat if isinstance(heartbeat, dict) else None,
        "commands": [c for c in commands if isinstance(c, dict)]
        if isinstance(commands, list) else [],
    }


def _save_state(state: dict, path: Path | None = None) -> None:
    target = path or companion_link_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
    tmp.replace(target)


def _sanitize_heartbeat(payload: dict, now: datetime,
                        previous: dict | None = None) -> dict:
    body = payload if isinstance(payload, dict) else {}
    prev = previous if isinstance(previous, dict) else {}
    total = _int(body.get("storage_total_bytes"), minimum=1)
    free = _int(body.get("storage_free_bytes"), minimum=0)
    if free is not None and total is not None and free > total:
        free = total
    fresh = {
        "received_at": now.isoformat(),
        "received_epoch_ms": int(now.timestamp() * 1000),
        "app_version": _text(body.get("app_version")),
        "device_model": _text(body.get("device_model")),
        "android_version": _text(body.get("android_version")),
        "phase": _text(body.get("phase")),
        "detail": _text(body.get("detail")),
        "service_status": _text(body.get("service_status")),
        "wifi_ip": _text(body.get("wifi_ip")),
        "enabled": _flag(body.get("enabled")),
        "monitor_running": _flag(body.get("monitor_running")),
        "accessibility_enabled": _flag(body.get("accessibility_enabled")),
        "keyguard_locked": _flag(body.get("keyguard_locked")),
        "charging": _flag(body.get("charging")),
        "battery_pct": _int(body.get("battery_pct"), minimum=0, maximum=100),
        "storage_free_bytes": free,
        "storage_total_bytes": total,
        "visible_files": _int(body.get("visible_files"), minimum=0, default=0),
        "visible_bytes": _int(body.get("visible_bytes"), minimum=0, default=0),
        "photos_remaining": _int(body.get("photos_remaining"), default=-1),
        "completed_total": _int(body.get("completed_total"), minimum=0, default=0),
        "refused_count": _int(body.get("refused_count"), minimum=0, default=0),
        "uptime_seconds": _int(body.get("uptime_seconds"), minimum=0, default=0),
        "log_tail": _log_tail(body.get("log_tail")),
    }
    if prev:
        for key in fresh:
            if key in ("received_at", "received_epoch_ms"):
                continue
            if key not in body and key in prev:
                fresh[key] = prev[key]
    return fresh


def _command_age_seconds(command: dict, now: datetime) -> float | None:
    created = _parse_iso(command.get("created_at"))
    if created is None:
        return None
    return (now - created).total_seconds()


# --------------------------------------------------------------------------
# Oeffentliche Schnittstelle
# --------------------------------------------------------------------------
def record_heartbeat(payload: dict, now: datetime | None = None) -> dict:
    """Nimmt ein Lebenszeichen an und liefert die faelligen Befehle zurueck."""
    current = _utc(now)
    body = payload if isinstance(payload, dict) else {}
    with _LOCK:
        state = _load_state()
        state["last_heartbeat"] = _sanitize_heartbeat(
            body, current, previous=state.get("last_heartbeat"))

        commands = state["commands"]
        by_id = {str(c.get("id")): c for c in commands if c.get("id")}

        results = body.get("results")
        if isinstance(results, list):
            for item in results:
                if not isinstance(item, dict):
                    continue
                command = by_id.get(str(item.get("id") or ""))
                if command is None:
                    continue
                command["status"] = "done" if item.get("ok") else "error"
                command["finished_at"] = current.isoformat()
                command["result"] = _text(item.get("message"), RESULT_LIMIT)

        for command in commands:
            if command.get("status") not in _OPEN_STATUSES:
                continue
            age = _command_age_seconds(command, current)
            if age is not None and age > COMMAND_TTL_SECONDS:
                command["status"] = "expired"

        dispatched = [c for c in commands if c.get("status") == "pending"]
        for command in dispatched:
            command["status"] = "dispatched"
            command["dispatched_at"] = current.isoformat()

        state["commands"] = commands[-MAX_HISTORY:]
        _save_state(state)

    return {
        "ok": True,
        "commands": [{"id": c.get("id"), "action": c.get("action")}
                     for c in dispatched],
    }


def enqueue_command(action: str, now: datetime | None = None) -> dict:
    """Legt einen Befehl an; ein offener gleicher Befehl wird nicht verdoppelt."""
    key = str(action or "").strip()
    if key not in ALLOWED_COMMANDS:
        raise ValueError(f"Unbekannter Befehl: {action}")
    current = _utc(now)
    with _LOCK:
        state = _load_state()
        commands = state["commands"]
        for command in reversed(commands):
            if command.get("action") != key:
                continue
            if command.get("status") not in _OPEN_STATUSES:
                continue
            age = _command_age_seconds(command, current)
            if age is not None and age > COMMAND_TTL_SECONDS:
                continue
            return dict(command)

        command = {
            "id": "cmd-" + uuid.uuid4().hex[:10],
            "action": key,
            "label": ALLOWED_COMMANDS[key],
            "created_at": current.isoformat(),
            "status": "pending",
            "dispatched_at": None,
            "finished_at": None,
            "result": "",
        }
        commands.append(command)
        state["commands"] = commands[-MAX_HISTORY:]
        _save_state(state)
    return dict(command)


def companion_link_summary(now: datetime | None = None) -> dict:
    """Status der HTTP-Anbindung fuer die Statusseite (nur lesend)."""
    current = _utc(now)
    state = _load_state()
    heartbeat = state["last_heartbeat"]

    age_seconds = None
    if heartbeat:
        seen = _parse_iso(heartbeat.get("received_at"))
        if seen is not None:
            if seen > current:
                seen = current
            age_seconds = (current - seen).total_seconds()

    online = age_seconds is not None and age_seconds <= ONLINE_SECONDS
    recent = [dict(c) for c in state["commands"][-SUMMARY_COMMAND_LIMIT:]]
    recent.reverse()
    return {
        "online": online,
        "age_seconds": age_seconds,
        "last_heartbeat": heartbeat,
        "commands": recent,
        "allowed_commands": dict(ALLOWED_COMMANDS),
    }


def latest_http_storage(now: datetime | None = None) -> dict | None:
    """Speichermessung aus dem HTTP-Heartbeat, falls sie plausibel ist."""
    current = _utc(now)
    heartbeat = _load_state()["last_heartbeat"]
    if not heartbeat:
        return None
    total = _int(heartbeat.get("storage_total_bytes"), minimum=1)
    free = _int(heartbeat.get("storage_free_bytes"), minimum=0)
    if total is None or free is None or free > total:
        return None
    observed = _parse_iso(heartbeat.get("received_at"))
    if observed is None:
        return None
    if observed > current:
        observed = current
    age = (current - observed).total_seconds()
    return {
        "free_bytes": free,
        "total_bytes": total,
        "observed_at": observed.isoformat(),
        "observed_epoch_ms": int(observed.timestamp() * 1000),
        "stale": age > STORAGE_STALE_SECONDS,
    }


def latest_http_seen(now: datetime | None = None) -> datetime | None:
    """Zeitpunkt des letzten HTTP-Heartbeats (nie in der Zukunft)."""
    current = _utc(now)
    heartbeat = _load_state()["last_heartbeat"]
    if not heartbeat:
        return None
    seen = _parse_iso(heartbeat.get("received_at"))
    if seen is None:
        return None
    return min(seen, current)
