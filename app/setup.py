"""Setup as one plain function: CLI form and web form share it.

Nothing is written before every value passed, so a rejected form cannot leave a
half-configured install behind.
"""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

from . import (APP_BATCH_FOLDER, MAX_BATCH_GIB, MAX_DEEP_RESCAN_DAYS, MAX_STABLE_SECONDS,
               MIN_BATCH_GIB, MIN_DEEP_RESCAN_DAYS)
from . import (DEFAULT_ALERT_REPEAT_HOURS, DEFAULT_ALERT_STALL_HOURS,
               DEFAULT_BACKUP_TIMEOUT_HOURS, MAX_ALERT_REPEAT_HOURS,
               MAX_ALERT_STALL_HOURS, MAX_BACKUP_TIMEOUT_HOURS,
               MIN_ALERT_REPEAT_HOURS, MIN_ALERT_STALL_HOURS,
               MIN_BACKUP_TIMEOUT_HOURS)
from . import config_path
from .config import DEFAULTS, _validate_roots, ensure_state_dir, save_config_atomic
from .util import clamp, write_log

ROOTS = ("DropboxRoot", "OneDriveRoot", "ScreenshotsRoot", "InboxRoot", "SourceRoot",
         "StagingRoot", "ControlRoot")


def _folder(values: dict, name: str) -> str:
    return str(values.get(name, "")).strip()


def _number(values: dict, name: str, default: float, errors: list[str]) -> float:
    raw = str(values.get(name, "")).strip()
    if not raw:
        return float(default)
    try:
        return float(raw.replace(",", "."))
    except ValueError:
        errors.append(f"{name} is not a number: {raw!r}")
        return float(default)


def _http_url(values: dict, name: str, errors: list[str]) -> str:
    """Leer ist erlaubt; sonst nur http(s) mit Host und ohne Whitespace."""
    raw = str(values.get(name, "")).strip()
    if not raw:
        return ""
    if any(ch.isspace() for ch in raw):
        errors.append(f"{name} must be a http:// or https:// URL without whitespace.")
        return ""
    try:
        parts = urlsplit(raw)
        parts.port  # invalid ports raise ValueError
    except ValueError as exc:
        errors.append(f"{name} is not a valid URL: {exc}")
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        errors.append(f"{name} must be a http:// or https:// URL with a host.")
        return ""
    return raw


def _notify_url(values: dict, errors: list[str]) -> str:
    return _http_url(values, "NotifyUrl", errors)


def apply_setup(values: dict) -> dict:
    errors: list[str] = []
    cfg = dict(DEFAULTS)
    existing = config_path()
    if existing.exists():
        try:
            saved = json.loads(existing.read_text(encoding="utf-8"))
            if not isinstance(saved, dict):
                raise ValueError("Existing config must be a JSON object.")
            cfg.update(saved)
        except (OSError, ValueError) as exc:
            errors.append(f"Existing config could not be preserved: {exc}")

    raw_mode = str(values.get("TransportMode", "")).strip()
    transport_mode = raw_mode if raw_mode else (str(cfg.get("TransportMode", "App")).strip() or "App")
    if transport_mode not in ("App", "HTTP"):
        errors.append(f"TransportMode must be 'App' or 'HTTP' (got {transport_mode!r}).")
        transport_mode = "App"

    folders = {name: _folder(values, name) for name in ROOTS}
    required_folders = ("SourceRoot", "ControlRoot") if transport_mode == "HTTP" else ("SourceRoot", "StagingRoot", "ControlRoot")
    for name in required_folders:
        if not folders[name]:
            errors.append(f"{name} is required.")
    has_clouds = bool(folders["DropboxRoot"]) or bool(folders["OneDriveRoot"])
    has_inbox = bool(folders["InboxRoot"])
    if has_inbox and not has_clouds:
        errors.append("Import needs a cloud folder (DropboxRoot or OneDriveRoot) when InboxRoot is set.")
    elif has_clouds and not has_inbox:
        errors.append("Import needs both cloud folders, DropboxRoot and InboxRoot "
                      "(leave both empty to import nothing).")

    batch = clamp(_number(values, "BatchGiB", 5.0, errors), MIN_BATCH_GIB, MAX_BATCH_GIB)
    stable_s = clamp(_number(values, "StableSeconds", 120.0, errors), 0, MAX_STABLE_SECONDS)
    rescan = max(0.0, _number(values, "RescanMinutes", 360.0, errors))
    deep_days = clamp(_number(values, "DeepRescanDays", 7.0, errors),
                      MIN_DEEP_RESCAN_DAYS, MAX_DEEP_RESCAN_DAYS)
    timeout_h = clamp(_number(values, "BackupTimeoutHours",
                              DEFAULT_BACKUP_TIMEOUT_HOURS, errors),
                      MIN_BACKUP_TIMEOUT_HOURS, MAX_BACKUP_TIMEOUT_HOURS)
    stall_h = clamp(_number(values, "AlertStallHours",
                            DEFAULT_ALERT_STALL_HOURS, errors),
                    MIN_ALERT_STALL_HOURS, MAX_ALERT_STALL_HOURS)
    repeat_h = clamp(_number(values, "AlertRepeatHours",
                             DEFAULT_ALERT_REPEAT_HOURS, errors),
                     MIN_ALERT_REPEAT_HOURS, MAX_ALERT_REPEAT_HOURS)
    notify_url = _notify_url(values, errors)
    raw_token = str(values.get("NotifyToken", ""))
    notify_token = raw_token.strip()
    if any(ch in raw_token for ch in ("\r", "\n")):
        errors.append("NotifyToken must not contain line breaks.")
        notify_token = ""
    elif notify_token:
        try:
            notify_token.encode("latin-1")
        except UnicodeEncodeError:
            errors.append("NotifyToken must contain ASCII/Latin-1 characters only.")
            notify_token = ""

    # Leeres Passwortfeld im Web-Formular erhaelt ein bestehendes Token, solange
    # NotifyUrl aktiv bleibt; wird NotifyUrl geleert, verschwindet auch das Token.
    if not notify_url:
        effective_token = ""
    elif notify_token:
        effective_token = notify_token
    else:
        effective_token = str(cfg.get("NotifyToken", "") or "").strip()
    vinted_url = _http_url(values, "VintedGateUrl", errors)
    vinted_root = _folder(values, "VintedRoot") or "/data/vinted"
    if any(ch in vinted_root for ch in ("\r", "\n")):
        errors.append("VintedRoot must not contain line breaks.")
        vinted_root = "/data/vinted"
    raw_vinted_token = str(values.get("VintedGateToken", ""))
    vinted_token = raw_vinted_token.strip()
    if any(ch in raw_vinted_token for ch in ("\r", "\n")):
        errors.append("VintedGateToken must not contain line breaks.")
        vinted_token = ""
    elif vinted_token:
        try:
            vinted_token.encode("latin-1")
        except UnicodeEncodeError:
            errors.append("VintedGateToken must contain ASCII/Latin-1 characters only.")
            vinted_token = ""
    if not vinted_url:
        effective_vinted_token = ""
    elif vinted_token:
        effective_vinted_token = vinted_token
    else:
        effective_vinted_token = str(cfg.get("VintedGateToken", "") or "").strip()

    raw_companion_token = str(values.get("CompanionToken", ""))
    companion_token = raw_companion_token.strip()
    if any(ch in raw_companion_token for ch in ("\r", "\n")):
        errors.append("CompanionToken must not contain line breaks.")
        companion_token = ""
    elif companion_token:
        try:
            companion_token.encode("latin-1")
        except UnicodeEncodeError:
            errors.append("CompanionToken must contain ASCII/Latin-1 characters only.")
            companion_token = ""
    clear_companion = str(values.get("ClearCompanionToken", "")).strip().lower() in ("1", "true", "on", "yes")
    if clear_companion:
        effective_companion_token = ""
    elif companion_token:
        effective_companion_token = companion_token
    else:
        effective_companion_token = str(cfg.get("CompanionToken", "") or "").strip()

    cfg.update({
        "TransportMode": transport_mode, "ConnectionMode": "App",
        "CompanionToken": effective_companion_token,
        "ImportEnabled": has_clouds and has_inbox,
        "DropboxRoot": folders["DropboxRoot"],
        "OneDriveRoot": folders["OneDriveRoot"],
        "ScreenshotsRoot": folders["ScreenshotsRoot"],
        "InboxRoot": folders["InboxRoot"],
        "SourceRoot": folders["SourceRoot"], "StagingRoot": folders["StagingRoot"],
        "ControlRoot": folders["ControlRoot"],
        "BatchGiB": batch, "StableMinutes": stable_s / 60,
        "RescanMinutes": int(rescan), "DeepRescanDays": int(deep_days),
        "BackupTimeoutHours": timeout_h,
        "NotifyUrl": notify_url, "NotifyToken": effective_token,
        "VintedGateUrl": vinted_url, "VintedGateToken": effective_vinted_token,
        "VintedRoot": vinted_root,
        "AlertStallHours": stall_h, "AlertRepeatHours": repeat_h,
    })
    if not errors:
        try:
            _validate_roots(cfg)
        except ValueError as exc:
            errors.append(str(exc))
    if errors:
        return {"ok": False, "errors": errors}

    for name in ROOTS:
        if folders[name]:
            Path(folders[name]).mkdir(parents=True, exist_ok=True)
    if transport_mode != "HTTP" and folders["StagingRoot"]:
        (Path(folders["StagingRoot"]) / APP_BATCH_FOLDER).mkdir(parents=True, exist_ok=True)
    ensure_state_dir()
    save_config_atomic(cfg)
    if transport_mode == "HTTP":
        write_log("Setup saved. TransportMode: HTTP (zero-copy direct pull).", "OK")
    else:
        write_log("Setup saved. Handover folder: "
                  f"{folders['StagingRoot']}/{APP_BATCH_FOLDER}", "OK")
    return {"ok": True, "errors": [], "config": cfg}
