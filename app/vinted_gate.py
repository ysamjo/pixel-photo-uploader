"""Vinted-Gate: fragt den Dienst vinted-kleidung (POST /gate), ob ein Bild ein Verkaufsfoto ist.

Nur Standbilder werden gefragt (nie Videos/RAWs). Jeder Fehler fuehrt fail-open
zu "archive": kein Bild geht verloren und der Import bricht nie ab.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

VINTED_STILL_SUFFIXES = frozenset({
    ".jpg", ".jpeg", ".jpe", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif",
})
GATE_TIMEOUT_SECONDS = 8.0
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
GATE_PARALLEL_CHECKS = 4
DEFAULT_DEFER_DIR = "_warteschlange"


def is_vinted_still(path: Path | str) -> bool:
    """True fuer Bild-Endungen, die das Gate pruefen kann (keine Videos/RAWs)."""
    return Path(str(path)).suffix.lower() in VINTED_STILL_SUFFIXES


def _multipart(field: str, filename: str, data: bytes) -> tuple[bytes, str]:
    boundary = f"----ppu-vinted-{uuid.uuid4().hex}"
    safe_name = Path(filename).name.replace('"', "_").replace("\r", "_").replace("\n", "_")
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field}"; filename="{safe_name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8")
    body = head + data + f"\r\n--{boundary}--\r\n".encode("utf-8")
    return body, f"multipart/form-data; boundary={boundary}"


def _safe_defer_dir(raw) -> str:
    name = str(raw or "").strip()
    if not name or name.startswith(".") or "/" in name or "\\" in name or name == "..":
        return DEFAULT_DEFER_DIR
    return name


def _from_payload(payload) -> dict:
    if not isinstance(payload, dict):
        return {"action": "archive", "failed": True, "reason": "Antwort kein JSON-Objekt"}
    decision = str(payload.get("decision") or "").strip().lower()
    if decision in ("vinted", "review", "archive"):
        return {"action": decision, "reason": str(payload.get("reason") or ""), "gate": payload}
    if str(payload.get("action") or "").strip().lower() == "defer":
        return {"action": "defer", "reason": str(payload.get("detail") or "defer"),
                "defer_dir": _safe_defer_dir(payload.get("defer_dir"))}
    return {"action": "archive", "failed": True,
            "reason": f"unbekannte Entscheidung {decision!r}"}


def _from_http_error(exc: urllib.error.HTTPError) -> dict:
    try:
        raw = exc.read()
    except Exception:
        raw = b""
    payload = None
    if raw:
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            payload = None
    if exc.code == 503 and isinstance(payload, dict) \
            and str(payload.get("action") or "").strip().lower() == "defer":
        return {"action": "defer", "reason": str(payload.get("detail") or "defer"),
                "defer_dir": _safe_defer_dir(payload.get("defer_dir"))}
    return {"action": "archive", "failed": True, "reason": f"Gate-Fehler HTTP {exc.code}"}


def check_image(gate_url: str, path: Path, token: str = "") -> dict:
    """Fragt /gate fuer ein Bild und liefert {"action": ...}.

    action: "vinted" | "review" | "archive" | "defer".
    "failed": True markiert einen Fallback ins Archiv (Dienst offline/Fehler).
    """
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        return {"action": "archive", "failed": True, "reason": f"nicht lesbar: {exc}"}
    if len(data) > MAX_UPLOAD_BYTES:
        return {"action": "archive", "failed": True, "reason": "Datei zu gross fuer Gate"}
    body, content_type = _multipart("file", Path(path).name, data)
    headers = {"Content-Type": content_type, "Accept": "application/json"}
    if token:
        headers["X-VK-Token"] = token
    req = urllib.request.Request(
        gate_url.rstrip("/") + "/gate", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=GATE_TIMEOUT_SECONDS) as resp:
            status = resp.status
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        return _from_http_error(exc)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"action": "archive", "failed": True, "reason": f"Gate nicht erreichbar: {exc}"}
    if status != 200:
        return {"action": "archive", "failed": True, "reason": f"unerwarteter Status {status}"}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        return {"action": "archive", "failed": True, "reason": f"Antwort unlesbar: {exc}"}
    return _from_payload(payload)


def classify_paths(gate_url: str, paths: list[Path], token: str = "",
                   workers: int = GATE_PARALLEL_CHECKS, on_progress=None) -> dict[Path, dict]:
    """Prueft mehrere Bilder parallel (2-4 gleichzeitig) und liefert Ergebnisse je Pfad."""
    results: dict[Path, dict] = {}
    if not paths:
        return results
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(paths)))) as pool:
        futures = {pool.submit(check_image, gate_url, p, token): p for p in paths}
        for fut in as_completed(futures):
            p = futures[fut]
            try:
                results[p] = fut.result()
            except Exception as exc:  # fail-open: nie den Import abbrechen
                results[p] = {"action": "archive", "failed": True,
                              "reason": f"Gate-Fehler: {exc}"}
            if on_progress is not None:
                on_progress(p)
    return results
