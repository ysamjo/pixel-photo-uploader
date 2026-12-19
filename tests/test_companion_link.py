"""HTTP-Anbindung des Companions: Lebenszeichen, Befehle, Speichermessung."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from app import companion_link_path
from app.companion_link import (ALLOWED_COMMANDS, COMMAND_TTL_SECONDS,
                                MAX_HISTORY, MAX_LOG_LINES, ONLINE_SECONDS,
                                companion_link_summary, enqueue_command,
                                latest_http_seen, latest_http_storage,
                                record_heartbeat)

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
GIB = 1024**3


@pytest.fixture
def state(tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setenv("PPU_STATE_DIR", str(root))
    return root


def _payload(**overrides) -> dict:
    body = {
        "app_version": "1.2.19",
        "device_model": "Pixel 1",
        "android_version": "10",
        "phase": "Sicherung läuft",
        "detail": "3 von 10",
        "service_status": "ok",
        "wifi_ip": "192.168.178.99",
        "enabled": True,
        "monitor_running": True,
        "accessibility_enabled": True,
        "keyguard_locked": False,
        "charging": True,
        "battery_pct": 82,
        "storage_free_bytes": 5 * GIB,
        "storage_total_bytes": 24 * GIB,
        "visible_files": 120,
        "visible_bytes": 3 * GIB,
        "photos_remaining": 420,
        "completed_total": 9000,
        "refused_count": 2,
        "uptime_seconds": 3600,
        "log_tail": ["Zeile A", "Zeile B"],
    }
    body.update(overrides)
    return body


# --------------------------------------------------------------------------
# Heartbeat
# --------------------------------------------------------------------------
def test_heartbeat_wird_gespeichert_und_sanitized(state):
    payload = _payload(
        app_version="x" * 900,
        battery_pct=180,
        storage_free_bytes=-5,
        storage_total_bytes=30 * GIB,
        visible_files="viele",
        photos_remaining=None,
        log_tail=[f"Zeile {i}" for i in range(MAX_LOG_LINES + 15)],
        unexpected="ignorieren",
    )
    payload["log_tail"][-1] = "y" * 500

    result = record_heartbeat(payload, now=NOW)
    assert result == {"ok": True, "commands": []}

    summary = companion_link_summary(now=NOW)
    beat = summary["last_heartbeat"]
    assert beat["received_at"] == NOW.isoformat()
    assert beat["received_epoch_ms"] == int(NOW.timestamp() * 1000)
    assert len(beat["app_version"]) == 400
    assert beat["battery_pct"] is None            # ausserhalb 0..100
    assert beat["storage_free_bytes"] is None     # negativ -> unbrauchbar
    assert beat["storage_total_bytes"] == 30 * GIB
    assert beat["visible_files"] == 0             # unlesbar -> Standard
    assert beat["photos_remaining"] == -1         # Standard -1
    assert beat["enabled"] is True
    assert beat["keyguard_locked"] is False
    assert len(beat["log_tail"]) == MAX_LOG_LINES
    assert len(beat["log_tail"][-1]) == 300
    assert beat["log_tail"][0] == "Zeile 15"   # nur die letzten 40 Zeilen
    assert "unexpected" not in beat


def test_heartbeat_ohne_nutzbare_felder_bleibt_defensiv(state):
    record_heartbeat({"battery_pct": "abc", "log_tail": "keine Liste"}, now=NOW)
    beat = companion_link_summary(now=NOW)["last_heartbeat"]
    assert beat["battery_pct"] is None
    assert beat["log_tail"] == []
    assert beat["phase"] == ""


def test_online_fenster(state):
    record_heartbeat(_payload(), now=NOW)
    fresh = companion_link_summary(now=NOW + timedelta(seconds=ONLINE_SECONDS))
    assert fresh["online"] is True
    assert fresh["age_seconds"] == ONLINE_SECONDS

    stale = companion_link_summary(
        now=NOW + timedelta(seconds=ONLINE_SECONDS + 1))
    assert stale["online"] is False
    assert stale["age_seconds"] > ONLINE_SECONDS
    assert stale["allowed_commands"] == ALLOWED_COMMANDS


def test_zukunft_heartbeat_zaehlt_als_jetzt(state):
    record_heartbeat(_payload(), now=NOW + timedelta(hours=3))
    assert latest_http_seen(now=NOW) == NOW
    summary = companion_link_summary(now=NOW)
    assert summary["online"] is True
    assert summary["age_seconds"] == 0


# --------------------------------------------------------------------------
# Befehle
# --------------------------------------------------------------------------
def test_befehl_einreihen_deduplizieren_ausliefern_verbuchen(state):
    first = enqueue_command("diagnose", now=NOW)
    assert first["id"].startswith("cmd-")
    assert first["status"] == "pending"
    assert first["label"] == ALLOWED_COMMANDS["diagnose"]

    wieder = enqueue_command("diagnose", now=NOW + timedelta(seconds=30))
    assert wieder["id"] == first["id"]
    other = enqueue_command("clear_archive", now=NOW)
    assert other["id"] != first["id"]

    ausgeliefert = record_heartbeat(_payload(), now=NOW + timedelta(seconds=60))
    assert {c["action"] for c in ausgeliefert["commands"]} == {
        "diagnose", "clear_archive"}
    assert ausgeliefert["ok"] is True

    summary = companion_link_summary(now=NOW + timedelta(seconds=90))
    assert {c["id"] for c in summary["commands"]} == {first["id"], other["id"]}
    assert all(c["status"] == "dispatched" for c in summary["commands"])

    verbucht = record_heartbeat(_payload(results=[
        {"id": first["id"], "ok": True, "message": "12 Bilder sichtbar"},
        {"id": other["id"], "ok": False, "message": "x" * 900},
        {"id": "cmd-unbekannt", "ok": True, "message": "ignorieren"},
    ]), now=NOW + timedelta(seconds=120))
    assert verbucht["commands"] == []

    done = {c["id"]: c for c in companion_link_summary(
        now=NOW + timedelta(seconds=150))["commands"]}
    assert done[first["id"]]["status"] == "done"
    assert done[first["id"]]["result"] == "12 Bilder sichtbar"
    assert done[first["id"]]["finished_at"] == (
        NOW + timedelta(seconds=120)).isoformat()
    assert done[other["id"]]["status"] == "error"
    assert len(done[other["id"]]["result"]) == 800

    # Nach dem Abschluss darf derselbe Befehl neu eingereiht werden.
    neu = enqueue_command("diagnose", now=NOW + timedelta(seconds=180))
    assert neu["id"] != first["id"]


def test_unbekannter_befehl_wirft_value_error(state):
    with pytest.raises(ValueError) as error:
        enqueue_command("werksreset", now=NOW)
    assert "Unbekannter Befehl" in str(error.value)
    assert "werksreset" in str(error.value)
    assert companion_link_path().exists() is False


def test_ttl_markiert_abgelaufene_befehle(state):
    alt = enqueue_command("reset_error", now=NOW)
    grenze = NOW + timedelta(seconds=COMMAND_TTL_SECONDS + 1)
    record_heartbeat(_payload(), now=grenze)

    summary = companion_link_summary(now=grenze)
    assert summary["commands"][0]["status"] == "expired"
    assert summary["commands"][0]["id"] == alt["id"]

    # Abgelaufen zaehlt nicht als Duplikat: ein neuer Befehl entsteht.
    neu = enqueue_command("reset_error", now=grenze)
    assert neu["id"] != alt["id"]
    assert neu["status"] == "pending"


def test_verlauf_bleibt_begrenzt(state):
    ids = []
    for index in range(MAX_HISTORY + 6):
        stamp = NOW + timedelta(seconds=3 * index)
        command = enqueue_command("diagnose", now=stamp)
        ids.append(command["id"])
        record_heartbeat(_payload(), now=stamp + timedelta(seconds=1))
        record_heartbeat(
            _payload(results=[{"id": command["id"], "ok": True,
                               "message": "ok"}]),
            now=stamp + timedelta(seconds=2))

    assert len(ids) == len(set(ids))
    gespeichert = json.loads(companion_link_path().read_text(encoding="utf-8"))
    assert len(gespeichert["commands"]) == MAX_HISTORY
    assert gespeichert["commands"][-1]["id"] == ids[-1]


# --------------------------------------------------------------------------
# Speichermessung
# --------------------------------------------------------------------------
def test_latest_http_storage_gueltig_und_stale(state):
    record_heartbeat(_payload(), now=NOW)
    result = latest_http_storage(now=NOW + timedelta(minutes=5))
    assert result == {
        "free_bytes": 5 * GIB,
        "total_bytes": 24 * GIB,
        "observed_at": NOW.isoformat(),
        "observed_epoch_ms": int(NOW.timestamp() * 1000),
        "stale": False,
    }
    assert latest_http_storage(now=NOW + timedelta(hours=2))["stale"] is True


def test_latest_http_storage_ohne_plausible_werte(state):
    assert latest_http_storage(now=NOW) is None
    record_heartbeat(_payload(storage_total_bytes=None), now=NOW)
    assert latest_http_storage(now=NOW) is None
    record_heartbeat(_payload(storage_free_bytes=None), now=NOW)
    assert latest_http_storage(now=NOW) is None


def test_latest_http_seen_ohne_heartbeat(state):
    assert latest_http_seen(now=NOW) is None


# --------------------------------------------------------------------------
# Defensive Dateizustaende
# --------------------------------------------------------------------------
@pytest.mark.parametrize("inhalt", ["", "kein json", "[1, 2, 3]", "{}",
                                    '{"last_heartbeat": 7, "commands": "x"}'])
def test_kaputte_datei_liefert_leerzustand(state, inhalt):
    companion_link_path().write_text(inhalt, encoding="utf-8")

    summary = companion_link_summary(now=NOW)
    assert summary["online"] is False
    assert summary["age_seconds"] is None
    assert summary["last_heartbeat"] is None
    assert summary["commands"] == []
    assert summary["allowed_commands"] == ALLOWED_COMMANDS
    assert latest_http_storage(now=NOW) is None
    assert latest_http_seen(now=NOW) is None

    # Schreiben repariert den Zustand.
    assert record_heartbeat(_payload(), now=NOW)["ok"] is True
    assert companion_link_summary(now=NOW)["online"] is True


def test_schreiben_ist_atomar(state):
    record_heartbeat(_payload(), now=NOW)
    assert companion_link_path().exists()
    assert not list(state.glob("companion-link.json.tmp"))
