"""Web UI: status, setup form and run buttons. CLI and watcher stay authoritative.

The page is server-rendered HTML with a meta refresh, so it works without
assets, JavaScript or a second port. The buttons only queue a request; the
watcher process is the one that runs the cycle (see runner.py).
"""
from __future__ import annotations

import html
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
from .alerts import LABELS as ALERT_LABELS
from .alerts import _hours as _alert_hours
from .alerts import alert_summary, send_test_notification
from .setup import apply_setup

REFRESH_SECONDS = 45
COMPANION_LOG_NAME = "companion-log.txt"


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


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


# Deutsche Schreibweise: Punkt als Tausendertrenner, Komma als Dezimaltrenner.
_DE_DIGITS = str.maketrans({",": ".", ".": ","})


def _german(value, decimals: int = 0) -> str:
    return f"{float(value):,.{decimals}f}".translate(_DE_DIGITS)


def _gib(value) -> str:
    try:
        return f"{_german(float(value) / 1024**3, 2)} GiB"
    except (TypeError, ValueError):
        return "-"


def _number(value) -> str:
    try:
        return _german(int(value))
    except (TypeError, ValueError):
        return "-"


def _num(value) -> str:
    try:
        return f"{float(value):g}".translate(_DE_DIGITS)
    except (TypeError, ValueError):
        return "-"


PAGE_STYLE = """
body{font:15px/1.45 ui-sans-serif,system-ui,sans-serif;margin:0;padding:20px;background:#f6f7f9;color:#1c2024}
h1{font-size:19px;margin:0 0 4px}
.sub{color:#6b7480;margin:0 0 18px;font-size:13px}
h2{font-size:13px;text-transform:uppercase;letter-spacing:.04em;color:#6b7480;margin:22px 0 8px}
section{background:#fff;border:1px solid #e3e6ea;border-radius:10px;padding:14px 16px;margin-bottom:14px}
ul{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:6px 26px}
li{min-width:120px}
b{display:block;font-size:22px;font-weight:600}
span{color:#6b7480;font-size:12px}
.pill{display:inline-block;padding:2px 9px;border-radius:99px;font-size:12px;background:#e8f0fe;color:#1a56b4}
.pill.idle{background:#e6f4ea;color:#1e7e34}.pill.busy{background:#fce8e6;color:#b3261e}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
button{font:inherit;padding:8px 14px;border-radius:8px;border:1px solid #c9ced4;background:#fff;cursor:pointer}
button.primary{background:#1a56b4;border-color:#1a56b4;color:#fff}
label{display:block;font-size:12px;color:#6b7480;margin:10px 0 3px}
input{font:inherit;padding:7px 9px;border:1px solid #c9ced4;border-radius:8px;width:min(460px,100%);box-sizing:border-box}
.note{font-size:13px;color:#6b7480;margin:8px 0}
.err{color:#b3261e}.ok{color:#1e7e34}
.alert-banner{background:#fff4e5;border:2px solid #d97706;border-left-width:8px;color:#7c2d12}
.alert-banner h2{color:#b45309;margin-top:0}
.alert-banner ul{display:block;gap:0}
.alert-banner li{min-width:0;margin:5px 0}
pre{background:#12161a;color:#d7dde3;padding:12px;border-radius:8px;font-size:12px;overflow:auto;max-height:330px;margin:0;white-space:pre-wrap;word-break:break-word}
"""


SETUP_FIELDS = (
    ("SourceRoot", "Archiv-Ordner (von hier wird nur kopiert)", True),
    ("StagingRoot", "Uebergabe-Ordner (Resilio-Freigabe A)", True),
    ("ControlRoot", "Rueckbeleg-Ordner (Resilio-Freigabe B)", True),
    ("InboxRoot", "Inbox-Ordner (lokaler Eingang)", False),
    ("DropboxRoot", "Dropbox-Ordner (leer = kein Import)", False),
    ("OneDriveRoot", "OneDrive-Ordner (leer = kein Import)", False),
    ("BatchGiB", "Batch-groesse in GiB (0,25 bis 10)", False),
    ("StableSeconds", "Stabilitaet in Sekunden", False),
    ("RescanMinutes", "Grundabgleich alle Minuten", False),
    ("DeepRescanDays", "Vollabgleich alle Tage", False),
    ("BackupTimeoutHours", "Abbruch nach Stunden ohne Rueckbeleg (1 bis 720)", False),
    ("NotifyUrl", "Benachrichtigungs-URL (leer = aus; ntfy, Telegram oder Webhook)", False),
    ("NotifyToken", "Zugriffstoken fuer Benachrichtigungen (optional)", False),
    ("VintedGateUrl", "Vinted-Gate-URL (leer = aus; z. B. http://192.168.178.162:8090)", False),
    ("VintedGateToken", "Token fuer das Vinted-Gate (optional)", False),
    ("VintedRoot", "Vinted-Ordner (Bind-Mount fuer _eingang/_warteschlange)", False),
    ("AlertStallHours", "Stillstand melden nach Stunden (1 bis 168)", False),
    ("AlertRepeatHours", "Erinnerung alle Stunden (0 = keine Wiederholung)", False),
)
SETUP_DEFAULTS = {
    "SourceRoot": "/data/archive", "StagingRoot": "/data/staging",
    "ControlRoot": "/data/control", "InboxRoot": "/data/inbox",
    "DropboxRoot": "/data/dropbox", "OneDriveRoot": "/data/onedrive",
    "BatchGiB": "5", "StableSeconds": "120", "RescanMinutes": "360",
    "DeepRescanDays": "7", "BackupTimeoutHours": "24",
    "NotifyUrl": "", "NotifyToken": "", "AlertStallHours": "6",
    "AlertRepeatHours": "24",
    "VintedGateUrl": "", "VintedGateToken": "", "VintedRoot": "/data/vinted",
}

def _alert_banner(info: dict) -> str:
    summary = info.get("alerts") or {}
    active = list(summary.get("active") or [])
    if not active:
        return ""
    details = summary.get("details") or {}
    rows = "".join(
        f"<li><b>{_esc(ALERT_LABELS.get(kind, kind))}</b>: "
        f"{_esc((details.get(kind) or {}).get('message') or '')}</li>"
        for kind in active
    )
    hint = ("<p class=\"note\">Aktiviere Benachrichtigungen mit einer NotifyUrl "
            "in der Einrichtung, damit dieser Alarm auch als Push-Nachricht "
            "ankommt.</p>" if not summary.get("configured") else "")
    return (
        "<section class=\"alert-banner\" role=\"alert\">"
        "<h2>Warnung: der Upload braucht Aufmerksamkeit</h2>"
        f"<ul>{rows}</ul>{hint}</section>"
    )


def render_page(info: dict, log_lines=(), message: str = "",
                message_kind: str = "ok", values: dict | None = None,
                companion_lines=()) -> str:
    if info.get("configured"):
        pending = str(info.get("pending") or "")
        running = str(info.get("running") or "")
        if running:
            state, css = "Laeuft gerade", "busy"
        elif pending:
            state, css = ("Vollabgleich eingereiht" if pending == "deep"
                          else "Sync eingereiht"), "busy"
        else:
            state, css = "Bereit", "idle"
        counters = (
            f"<li><b>{_number(info.get('catalog_files'))}</b>im Katalog</li>"
            f"<li><b>{_number(info.get('open_stable'))}</b>offen ({_gib(info.get('open_bytes'))})</li>"
            f"<li><b>{_number(info.get('staged'))}</b>auf dem Pixel</li>"
            f"<li><b>{_number(info.get('completed'))}</b>abgeschlossen</li>"
            f"<li><b>{_gib(info.get('completed_verified_bytes'))}</b>belegt hochgeladen<br>"
            f"<span>{_number(info.get('completed_verified_count'))} Dateien mit Rückbeleg</span></li>"
            f"<li><b>{_gib(info.get('completed_assumed_bytes'))}</b>nur angenommen<br>"
            f"<span>{_number(info.get('completed_assumed_count'))} Dateien ohne Beleg, "
            f"Archiv-Kopie bleibt</span></li>"
            f"<li><b>{_gib(info.get('completed_verified_bytes_24h'))}</b>belegt in den letzten 24 h<br>"
            f"<span>{_gib(info.get('completed_assumed_bytes_24h'))} davon angenommen</span></li>"
            f"<li><b>{_number(info.get('unverified'))}</b>unbestätigt "
            f"({_number(info.get('unverified_due'))} retry-bereit)</li>"
            f"<li><b>{_number(info.get('blocked'))}</b>blockiert</li>"
        )
        night = info.get("night")
        if night:
            label = "diese Nacht bisher" if night["ongoing"] else "letzte Nacht"
            counters += (
                f"<li><b>{_gib(night['receipt_bytes'])}</b>{label} (22–08 Uhr Berlin)<br>"
                f"<span>{_number(night['receipt_count'])} Dateien mit Pixel-Erfolgsbeleg; "
                f"{_gib(night['duplicate_bytes'])} Duplikate separat</span></li>"
            )
        settings = (
            f"Grundabgleich: alle {_number(info.get('rescan_minutes'))} min &middot; "
            f"Vollabgleich: alle {_num(info.get('deep_rescan_days'))} Tage &middot; "
            f"Stabilitaet: {_number(info.get('stable_seconds'))} s &middot; "
            f"Batch: {_num(info.get('batch_gib'))} GiB &middot; "
            f"Abbruch: nach {_num(info.get('backup_timeout_hours'))} h ohne Beleg"
        )
        status_section = (
            f"<section><ul>{counters}</ul>"
            f"<p class=\"note\">{settings}</p>"
            "<p class=\"note\">"
            f"Archiv: {_esc(info.get('archive'))}<br>"
            f"Ubergabe: {_esc(info.get('staging'))}<br>"
            f"Rueckbelege: {_esc(info.get('control'))}</p></section>"
        )
        actions = (
            "<section><div class=\"row\">"
            "<form method=\"post\" action=\"/api/sync\">"
            "<input type=\"hidden\" name=\"kind\" value=\"sync\">"
            "<button class=\"primary\" type=\"submit\">Sync jetzt</button></form>"
            "<form method=\"post\" action=\"/api/sync\">"
            "<input type=\"hidden\" name=\"kind\" value=\"deep\">"
            "<button type=\"submit\">Vollabgleich jetzt</button></form>"
            "<form method=\"post\" action=\"/api/notify/test\">"
            "<button type=\"submit\">Testmeldung senden</button></form>"
            "</div></section>"
        )
        refresh = f"<meta http-equiv=\"refresh\" content=\"{REFRESH_SECONDS}\">"
        setup_open = ""
    else:
        state, css = _esc(info.get("hint") or "Nicht eingerichtet"), "busy"
        status_section = actions = refresh = ""
        setup_open = " open"

    saved = dict(SETUP_DEFAULTS)
    saved.update({str(k): str(v) for k, v in (info.get("setup") or {}).items()})
    typed = dict(saved)
    typed.update({str(k): str(v) for k, v in (values or {}).items()})
    token_set = bool((info.get("setup") or {}).get("NotifyTokenSet"))
    vinted_token_set = bool((info.get("setup") or {}).get("VintedGateTokenSet"))
    field_parts = []
    for name, label, required in SETUP_FIELDS:
        req = " required" if required else ""
        if name in ("NotifyToken", "VintedGateToken"):
            is_set = token_set if name == "NotifyToken" else vinted_token_set
            placeholder = (" placeholder=\"Gespeichert (leer lassen zum Beibehalten)\""
                           if is_set else "")
            field_parts.append(
                f"<label>{_esc(label)}</label>"
                f"<input type=\"password\" name=\"{name}\" value=\"\""
                f" autocomplete=\"off\"{placeholder}{req}>"
            )
        else:
            field_parts.append(
                f"<label>{_esc(label)}</label>"
                f"<input name=\"{name}\" value=\"{_esc(typed.get(name, ''))}\"{req}>"
            )
    fields = "".join(field_parts)
    setup = (
        "<h2>Einrichtung</h2><section><details" + setup_open + ">"
        "<summary class=\"note\">Pfade und Groessen setzen (einmalig)</summary>"
        f"<form method=\"post\" action=\"/api/setup\">{fields}"
        "<div class=\"row\" style=\"margin-top:14px\">"
        "<button class=\"primary\" type=\"submit\">Speichern</button></div>"
        "</form></details></section>"
    )

    note = f"<p class=\"note {message_kind}\">{_esc(message)}</p>" if message else ""
    log = "\n".join(str(line) for line in log_lines) or "(noch kein Log)"
    pixel = ("\n".join(compact_companion(companion_lines))
             if info.get("configured") and companion_lines else "")
    important = ("\n".join(compact_companion(
                     [l for l in companion_lines
                      if "[FEHLER]" in l or "[PHASE]" in l or "[BEDIENUNGSHILFE]" in l]))
                 if info.get("configured") and companion_lines else "")
    pixel_section = (f"<h2>Pixel meldet</h2><section><pre>{_esc(pixel)}</pre></section>"
                     if pixel else "")
    if important:
        pixel_section += (f"<h2>Pixel: Phasen und Fehler</h2>"
                          f"<section><pre>{_esc(important)}</pre></section>")
    watchdog = info.get("photos_watchdog") or {}
    watchdog_section = (f'<h2>Google-Fotos-Wächter</h2><section><p>{_esc(watchdog.get("message"))}</p></section>'
                        if watchdog else "")
    return (
        "<!doctype html><html lang=\"de\"><head><meta charset=\"utf-8\">"
        f"<title>Pixel Photo Uploader</title>{refresh}"
        f"<style>{PAGE_STYLE}</style></head><body>"
        "<h1>Pixel Photo Uploader</h1>"
        f"<p class=\"sub\">v{_esc(info.get('version'))} &middot; App + Resilio "
        f"&middot; <span class=\"pill {css}\">{_esc(state)}</span> "
        "&middot; <a href=\"/dashboard\">Modernes Dashboard öffnen &rarr;</a></p>"
        f"{_alert_banner(info)}{note}{status_section}{actions}{setup}"
        f"{watchdog_section}{pixel_section}"
        "<h2>Letzte Meldungen</h2><section>"
        f"<pre>{_esc(log)}</pre></section>"
        "</body></html>"
    )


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

    def _page(message: str = "", kind: str = "ok", values: dict | None = None) -> str:
        from .config import load_config
        try:
            info = overview(load_config())
        except FileNotFoundError:
            info = {"version": APP_VERSION, "configured": False}
        except ValueError as exc:
            info = {"version": APP_VERSION, "configured": False}
            message, kind = str(exc), "err"
        return render_page(info, log_lines=read_log(120), message=message,
                           message_kind=kind, values=values,
                           companion_lines=companion_lines(info.get("control")))

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return _page()

    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard_page() -> str:
        return (STATIC_DIR / "dashboard.html").read_text(encoding="utf-8")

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
        return HTMLResponse(_page(result["message"], result.get("message_kind", "ok"), form))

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
        return HTMLResponse(_page(message, kind))

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "version": APP_VERSION}

    @app.get("/api/status")
    def api_status() -> dict:
        from .config import load_config
        try:
            return overview(load_config())
        except FileNotFoundError:
            return {"version": APP_VERSION, "configured": False,
                    "hint": "Noch nicht eingerichtet: Seite oeffnen und Einrichtung ausfuellen."}
        except ValueError as exc:
            return {"version": APP_VERSION, "configured": False, "hint": str(exc)}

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
