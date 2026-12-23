"""Web UI + API: modern dashboard served at /, setup endpoints, and sync triggers.

CLI and watcher stay authoritative. The dashboard buttons queue requests; the
watcher process is the one that runs the cycle (see runner.py).
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs

try:
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
except ImportError:  # pragma: no cover
    FastAPI = HTTPException = Request = Response = None  # type: ignore

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_ASSETS = {
    "dashboard.css": "text/css; charset=utf-8",
    "dashboard.js": "application/javascript; charset=utf-8",
}

from . import (APP_VERSION, DEFAULT_ALERT_REPEAT_HOURS, DEFAULT_ALERT_STALL_HOURS,
               MAX_ALERT_REPEAT_HOURS, MAX_ALERT_STALL_HOURS,
               MIN_ALERT_REPEAT_HOURS, MIN_ALERT_STALL_HOURS)
from . import log_path as default_log_path
from . import runner
from .alerts import _hours as _alert_hours
from .alerts import alert_summary, send_test_notification
from .setup import apply_setup

COMPANION_LOG_NAME = "companion-log.txt"


def overview(cfg: dict) -> dict:
    """Status numbers without printing (shared by CLI and web)."""
    from .batches import backup_timeout_hours, batch_gib_clamped
    from .store import (blocked_fingerprints, completion_totals, due_unverified,
                        load_catalog, load_completion_sets, load_staged,
                        unverified_fingerprints)
    from .sync import deep_rescan_days

    catalog = load_catalog()
    fps, _ = load_completion_sets()
    blocked = blocked_fingerprints()
    unverified = unverified_fingerprints()
    totals = completion_totals(include_night=True)
    stable_open = [e for e in catalog
                   if str(e.get("Stable")) == "True"
                   and str(e.get("Fingerprint", "")).lower() not in fps
                   and str(e.get("Fingerprint", "")).lower() not in blocked
                   and str(e.get("Fingerprint", "")).lower() not in unverified]
    stable_seconds = int(float(cfg.get("StableMinutes", 2.0)) * 60)
    setup = {
        "DropboxRoot": str(cfg.get("DropboxRoot", "")),
        "OneDriveRoot": str(cfg.get("OneDriveRoot", "")),
        "ScreenshotsRoot": str(cfg.get("ScreenshotsRoot", "") or ""),
        "InboxRoot": str(cfg.get("InboxRoot", "")),
        "SourceRoot": str(cfg.get("SourceRoot", "")),
        "StagingRoot": str(cfg.get("StagingRoot", "")),
        "ControlRoot": str(cfg.get("ControlRoot", "")),
        "BatchGiB": f"{batch_gib_clamped(cfg):g}",
        "StableSeconds": str(stable_seconds),
        "RescanMinutes": str(int(cfg.get("RescanMinutes", 360))),
        "DeepRescanDays": str(int(deep_rescan_days(cfg))),
        "BackupTimeoutHours": f"{backup_timeout_hours(cfg):g}",
        "NotifyUrl": str(cfg.get("NotifyUrl", "") or ""),
        # Token niemals im Klartext ueber /api/status oder HTML-Formular ausliefern.
        "NotifyToken": "",
        "NotifyTokenSet": bool(str(cfg.get("NotifyToken", "") or "").strip()),
        "VintedGateUrl": str(cfg.get("VintedGateUrl", "") or ""),
        # Gate-Token niemals im Klartext ausliefern.
        "VintedGateToken": "",
        "VintedGateTokenSet": bool(str(cfg.get("VintedGateToken", "") or "").strip()),
        "VintedRoot": str(cfg.get("VintedRoot", "/data/vinted") or "/data/vinted"),
        "AlertStallHours": f"{_alert_hours(cfg, 'AlertStallHours', DEFAULT_ALERT_STALL_HOURS, MIN_ALERT_STALL_HOURS, MAX_ALERT_STALL_HOURS):g}",
        "AlertRepeatHours": f"{_alert_hours(cfg, 'AlertRepeatHours', DEFAULT_ALERT_REPEAT_HOURS, MIN_ALERT_REPEAT_HOURS, MAX_ALERT_REPEAT_HOURS):g}",
    }
    return {
        "version": APP_VERSION,
        "configured": True,
        "archive": setup["SourceRoot"],
        "staging": setup["StagingRoot"],
        "control": setup["ControlRoot"],
        "import_enabled": bool(cfg.get("ImportEnabled")),
        "batch_gib": float(setup["BatchGiB"]),
        "stable_seconds": stable_seconds,
        "rescan_minutes": int(cfg.get("RescanMinutes", 360)),
        "deep_rescan_days": deep_rescan_days(cfg),
        "backup_timeout_hours": backup_timeout_hours(cfg),
        "catalog_files": len(catalog),
        "completed": len(fps),
        "completed_bytes": totals["bytes"],
        "completed_bytes_24h": totals["recent_bytes"],
        "completed_24h": totals["recent_count"],
        # Belegt vs. angenommen: "Assumed completed" ist kein Erfolgsbeleg.
        "completed_verified_bytes": totals["verified_bytes"],
        "completed_verified_count": totals["verified_count"],
        "completed_assumed_bytes": totals["assumed_bytes"],
        "completed_assumed_count": totals["assumed_count"],
        "completed_verified_bytes_24h": totals["recent_verified_bytes"],
        "completed_assumed_bytes_24h": totals["recent_assumed_bytes"],
        "night": totals["night"],
        "staged": len(load_staged()),
        "blocked": len(blocked),
        "unverified": len(unverified),
        "unverified_due": len(due_unverified()),
        "open_stable": len(stable_open),
        "open_bytes": sum(int(e.get("Size", 0) or 0) for e in stable_open),
        "running": runner.holder(),
        "pending": runner.pending_request(),
        "setup": setup,
        "alerts": alert_summary(cfg),
        "photos_watchdog": watchdog_status(),
    }


def watchdog_status() -> dict:
    from . import state_root
    path = state_root() / "photos-watchdog" / "photos-watchdog-status.json"
    try:
        status = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(status, dict):
            raise ValueError("Invalid watchdog status")
        if time.time() - float(status.get("observedAt", 0)) > 150:
            return {"state": "stale", "message": "Der Wächter hat seit mehr als 150 Sekunden keine Meldung geliefert."}
        return {k: status[k] for k in ("state", "message", "observedAt", "remaining", "cooldownUntil") if k in status}
    except (OSError, ValueError, TypeError):
        return {"state": "unavailable", "message": "Google-Fotos-Wächter noch nicht verbunden."}


SETUP_DEFAULTS = {
    "SourceRoot": "/data/archive", "StagingRoot": "/data/staging",
    "ControlRoot": "/data/control", "InboxRoot": "/data/inbox",
    "DropboxRoot": "/data/dropbox", "OneDriveRoot": "/data/onedrive",
    "ScreenshotsRoot": "",
    "BatchGiB": "5", "StableSeconds": "120", "RescanMinutes": "360",
    "DeepRescanDays": "7", "BackupTimeoutHours": "24",
    "NotifyUrl": "", "NotifyToken": "", "AlertStallHours": "6",
    "AlertRepeatHours": "24",
    "VintedGateUrl": "", "VintedGateToken": "", "VintedRoot": "/data/vinted",
}


def handle_setup(values: dict) -> dict:
    result = apply_setup(values)
    if not result["ok"]:
        return {"ok": False, "message": "; ".join(result["errors"]),
                "message_kind": "err"}
    cfg = result["config"]
    return {"ok": True,
            "message": f"Eingerichtet: Grundabgleich alle {cfg['RescanMinutes']} min, "
                       f"Vollabgleich alle {cfg['DeepRescanDays']} Tage.",
            "message_kind": "ok"}


def handle_request_sync(values: dict) -> dict:
    kind = "deep" if str(values.get("kind", "")).lower() == "deep" else "sync"
    runner.request_sync(kind)
    return {"ok": True, "kind": kind,
            "message": "Vollabgleich eingereiht." if kind == "deep"
            else "Sync eingereiht."}


def _form(request_body: bytes) -> dict:
    parsed = parse_qs(request_body.decode("utf-8", "replace"))
    return {k: v[0] for k, v in parsed.items() if v}


def read_log(lines: int = 200, path: Path | None = None) -> list[str]:
    p = path or default_log_path()
    if not p.exists():
        return []
    return p.read_text(encoding="utf-8", errors="replace").splitlines()[-max(1, lines):]


def companion_lines(control_root, limit: int = 15) -> list[str]:
    """Tail of what the Pixel app wrote into the return-receipt share.

    Routine-Herzschlaege des WorkManager (alle 15 min, Companion 1.2.18)
    fallen aus der Anzeige heraus: Sie wuerden sonst die letzten 15 Zeilen
    mit sich selbst fuellen. Ihre Schreibzeit bleibt im Log selbst das
    Lebenszeichen fuer die Alarm-Auswertung; nur die Anzeige filtert sie.
    Abweichungen (Neustart, fehlende Bedienungshilfe) bleiben sichtbar.
    """
    if not str(control_root or "").strip():
        return []
    p = Path(str(control_root)) / COMPANION_LOG_NAME
    if not p.is_file():
        return []
    lines = [line for line in p.read_text(encoding="utf-8", errors="replace").splitlines()
             if "[LEBENSZEICHEN] WorkManager: Überwachung läuft." not in line
             or "aber Bedienungshilfe fehlt" in line]
    return lines[-max(1, limit):]


_COMPANION_TIME = re.compile(r"^\d{4}-\d{2}-\d{2} (\d{2}:\d{2}:\d{2})  (.*)$")


def compact_companion(lines) -> list[str]:
    """Kuerzt Companion-Zeilen fuer die Anzeige: Uhrzeit ohne Datum, Wiederholungen als 'x N'."""
    result: list[str] = []
    previous = None
    count = 0
    for raw in lines:
        match = _COMPANION_TIME.match(raw)
        clock, text = (match.group(1), match.group(2)) if match else ("", raw)
        if text == previous:
            count += 1
            continue
        if previous is not None:
            result.append(_companion_line(previous_clock, previous, count))
        previous, previous_clock, count = text, clock, 1
    if previous is not None:
        result.append(_companion_line(previous_clock, previous, count))
    return result


def _companion_line(clock: str, text: str, count: int) -> str:
    head = f"{clock}  " if clock else ""
    tail = f"  (x {count})" if count > 1 else ""
    return f"{head}{text}{tail}"


def create_app() -> "FastAPI":
    app = FastAPI(title=f"Pixel Photo Uploader {APP_VERSION}")

    @app.get("/", response_class=HTMLResponse)
    def index() -> Response:
        return HTMLResponse(
            content=(STATIC_DIR / "dashboard.html").read_text(encoding="utf-8"),
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/dashboard")
    def dashboard_page():
        return RedirectResponse(url="/", status_code=307)

    @app.get("/static/{asset}")
    def static_asset(asset: str):
        media_type = STATIC_ASSETS.get(asset)
        if not media_type:
            raise HTTPException(status_code=404, detail="Asset not found")
        path = STATIC_DIR / asset
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Asset not found")
        return Response(
            content=path.read_text(encoding="utf-8"),
            media_type=media_type,
            headers={"Cache-Control": "no-cache"},
        )

    @app.post("/api/setup")
    async def setup(request: "Request"):
        form = _form(await request.body())
        result = handle_setup(form)
        if "application/json" in request.headers.get("accept", "").lower():
            return {"ok": bool(result["ok"]), "message": result["message"]}
        return RedirectResponse(url="/", status_code=303)

    @app.post("/api/sync")
    async def sync_now(request: "Request"):
        result = handle_request_sync(_form(await request.body()))
        if "application/json" in request.headers.get("accept", "").lower():
            return result
        return RedirectResponse(url="/", status_code=303)

    @app.post("/api/notify/test")
    def notify_test(request: "Request"):
        from .config import load_config
        try:
            cfg = load_config()
        except (FileNotFoundError, ValueError) as exc:
            message, kind = f"Testmeldung nicht möglich: {exc}", "err"
        else:
            try:
                ok, detail = send_test_notification(cfg)
            except Exception as exc:
                ok, detail = False, str(exc)
            message = ("Testmeldung gesendet." if ok
                       else f"Testmeldung fehlgeschlagen: {detail}")
            kind = "ok" if ok else "err"
        if "application/json" in request.headers.get("accept", "").lower():
            return {"ok": kind == "ok", "message": message}
        return RedirectResponse(url="/", status_code=303)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "version": APP_VERSION}

    @app.get("/api/status")
    def api_status() -> dict:
        from .config import load_config
        try:
            return overview(load_config())
        except FileNotFoundError:
            return {
                "version": APP_VERSION,
                "configured": False,
                "hint": "Noch nicht eingerichtet: Seite oeffnen und Einrichtung ausfuellen.",
                "setup": dict(SETUP_DEFAULTS),
                "photos_watchdog": watchdog_status(),
            }
        except ValueError as exc:
            return {
                "version": APP_VERSION,
                "configured": False,
                "hint": str(exc),
                "setup": dict(SETUP_DEFAULTS),
                "photos_watchdog": watchdog_status(),
            }

    @app.get("/api/dashboard")
    def api_dashboard() -> dict:
        from .config import load_config
        from .dashboard import dashboard_report
        try:
            cfg = load_config()
        except (FileNotFoundError, ValueError) as exc:
            return {"configured": False, "hint": str(exc),
                    "days": {}, "days_count": {}, "storage": None,
                    "issues": [], "companion": {"recent": [], "important": []},
                    "companion_link": None}
        return dashboard_report(cfg)

    @app.post("/api/companion/heartbeat")
    async def api_companion_heartbeat(request: "Request"):
        import asyncio
        from .companion_link import record_heartbeat
        raw = await request.body()
        if len(raw) > 65536:
            raise HTTPException(status_code=413, detail="Payload zu groß")
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, ValueError):
            raise HTTPException(status_code=400, detail="Ungültiges JSON")
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="JSON-Objekt erwartet")
        reply = await asyncio.to_thread(record_heartbeat, payload)
        reply["server_version"] = APP_VERSION
        return reply

    @app.get("/api/companion/link")
    def api_companion_link() -> dict:
        from .companion_link import companion_link_summary
        return companion_link_summary()

    @app.post("/api/companion/command")
    async def api_companion_command(request: "Request"):
        import asyncio
        from .companion_link import enqueue_command
        content_type = request.headers.get("content-type", "").lower()
        if "application/json" not in content_type:
            raise HTTPException(status_code=415, detail="JSON erforderlich")
        raw = await request.body()
        if len(raw) > 4096:
            raise HTTPException(status_code=413, detail="Payload zu groß")
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, ValueError):
            raise HTTPException(status_code=400, detail="Ungültiges JSON")
        action = str(body.get("action", "")).strip() if isinstance(body, dict) else ""
        try:
            cmd = await asyncio.to_thread(enqueue_command, action)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "command": cmd}

    @app.get("/api/photos-watchdog")
    def api_watchdog() -> dict:
        return watchdog_status()

    @app.get("/api/log", response_class=PlainTextResponse)
    def api_log(lines: int = 200) -> str:
        tail = read_log(lines)
        return "\n".join(tail) if tail else "(no log yet)"

    return app


if FastAPI is not None:
    app = create_app()
