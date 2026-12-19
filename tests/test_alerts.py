"""Stillstands-Alarme: Erkennung, Cooldown und Versand ohne Netzwerk."""
import json
import os
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from types import SimpleNamespace
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest

from app import alert_state_path, log_path
from app.alerts import (alert_summary, evaluate_and_notify, send_notification,
                        send_test_notification)
from app.night_report import ASSUMED_PREFIX, RECEIPT_REASON


@pytest.fixture
def env(tmp_path, monkeypatch):
    state = tmp_path / "state"
    control = tmp_path / "control"
    state.mkdir()
    control.mkdir()
    monkeypatch.setenv("PPU_STATE_DIR", str(state))
    cfg = {
        "ControlRoot": str(control),
        "NotifyUrl": "https://ntfy.sh/ppu-test",
        "NotifyToken": "",
        "AlertStallHours": 6,
        "AlertRepeatHours": 24,
    }
    return SimpleNamespace(state=state, control=control, cfg=cfg,
                           now=datetime.now(timezone.utc))


class FakeResponse:
    status = 200

    def close(self):
        pass


def _urlopen(records, fail=None):
    def opener(request, timeout=None):
        records.append(request)
        assert timeout == 15
        if fail:
            raise fail
        return FakeResponse()
    return opener


def _text(request) -> str:
    data = request.data.decode("utf-8")
    if "application/json" in request.headers.get("Content-type", ""):
        return " ".join(str(v) for v in json.loads(data).values())
    return data


def _staged(env, hours, stamp_field="StagedUtc"):
    (env.state / "staged.json").write_text(json.dumps([
        {"Fingerprint": "a1", "RelativePath": "2026.09/a.jpg",
         stamp_field: (env.now - timedelta(hours=hours)).isoformat()}
    ]), encoding="utf-8")


def _watchdog(env, state, hours_old=0):
    path = env.state / "photos-watchdog"
    path.mkdir(exist_ok=True)
    (path / "photos-watchdog-status.json").write_text(json.dumps({
        "state": state, "message": "Pixel ist gesperrt",
        "observedAt": (env.now - timedelta(hours=hours_old)).timestamp(),
    }), encoding="utf-8")


def _companion_log(env, lines, mtime=None):
    log = env.control / "companion-log.txt"
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if mtime is not None:
        os.utime(log, (mtime, mtime))


def _fehler_line(env, detail, offset_minutes=0):
    stamp = env.now + timedelta(minutes=offset_minutes)
    return f"{stamp:%Y-%m-%d %H:%M:%S}  [FEHLER] {detail}"


def _phase_line(env, detail, offset_minutes=0):
    stamp = env.now + timedelta(minutes=offset_minutes)
    return f"{stamp:%Y-%m-%d %H:%M:%S}  [PHASE] {detail}"


def _bedienung_line(env, detail, offset_minutes=0):
    stamp = env.now + timedelta(minutes=offset_minutes)
    return f"{stamp:%Y-%m-%d %H:%M:%S}  [BEDIENUNGSHILFE] {detail}"


def _storage_line(env, free, total, minutes_old=0):
    stamp = (env.now - timedelta(minutes=minutes_old)).astimezone(
        ZoneInfo("Europe/Berlin"))
    return f"{stamp:%Y-%m-%d %H:%M:%S}  Upload läuft  [SPEICHER frei={free} gesamt={total}]"


def test_upload_stall_bei_langer_warteschlange(env):
    _staged(env, 10)
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert "upload_stall" in result["sent"]
    assert result["active_count"] == 1
    assert "Stillstand" in _text(records[0])


def test_leere_queue_ist_kein_stillstand(env):
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == []
    assert result["active_count"] == 0
    assert records == []


def test_belegter_upload_unterdrueckt_stall(env):
    _staged(env, 10)
    path = env.state / "completed.csv"
    path.write_text(
        "Fingerprint,Sha256,RelativePath,Size,CompletedUtc,Reason\n"
        f"a1,,2026.09/a.jpg,10,{env.now.isoformat()},{RECEIPT_REASON}\n",
        encoding="utf-8")
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == []
    assert alert_summary(env.cfg)["active_count"] == 0

    # Nur angenommene Absagen sind kein Beleg (frischer Zustand, kein Beleg je gesehen).
    alert_state_path().unlink()
    path.write_text(
        "Fingerprint,Sha256,RelativePath,Size,CompletedUtc,Reason\n"
        f"a1,,2026.09/a.jpg,10,{(env.now - timedelta(hours=10)).isoformat()},"
        f"{ASSUMED_PREFIX} after retries\n", encoding="utf-8")
    assert "upload_stall" in evaluate_and_notify(
        env.cfg, now=env.now, urlopen=_urlopen(records))["sent"]


def test_pixel_offline_mit_altem_companion_log_schlaegt_sofort_an(env):
    _watchdog(env, "offline")
    log = env.control / "companion-log.txt"
    log.write_text("letzte Meldung\n", encoding="utf-8")
    old = (env.now - timedelta(hours=10)).timestamp()
    os.utime(log, (old, old))
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert "pixel_offline" in result["sent"]
    # Nur ADB-Port zu: der Text nennt den Wächter-Messausfall, nicht "Strom/Freigabe".
    assert "nicht messen (ADB)" in _text(records[0])
    assert "Resilio" in _text(records[0])


def test_pixel_offline_bei_frischem_log_wartet_die_frist_ab(env):
    _watchdog(env, "stale")
    log = env.control / "companion-log.txt"
    log.write_text("gerade eben\n", encoding="utf-8")
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == []
    # Erst wenn das Log die Stillstandsfrist ueberschreitet, meldet stale den Ausfall.
    later = evaluate_and_notify(env.cfg, now=env.now + timedelta(hours=7),
                                urlopen=_urlopen(records))
    assert later["sent"] == ["pixel_offline"]
    assert "Wächter" in _text(records[0])


def test_companion_fehler_ohne_rueckweg_alarmiert_sofort(env):
    """[FEHLER] ohne automatischen Rueckweg (z. B. Fotos nicht installiert) meldet sich."""
    _companion_log(env, [
        _phase_line(env, "5 stabile Dateien an Google Fotos übergeben."),
        _fehler_line(env, "Google Fotos ist nicht installiert."),
    ])
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == ["companion_error"]
    assert "Reset" in _text(records[0])
    assert "nicht installiert" in _text(records[0])
    assert result["active_count"] == 1


def test_voruebergehender_companion_fehler_loest_keinen_reset_alarm_aus(env):
    """Transiente Fehler (Überwachungsfehler) heilt die App selbst -> kein Reset-Alarm."""
    _companion_log(env, [
        _fehler_line(env, "Überwachungsfehler: Zugriff auf geteiltes Verzeichnis fehlgeschlagen"),
    ])
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == []
    assert "companion_error" not in result["sent"]


def test_companion_fehler_nach_phasenwechsel_ist_behoben(env):
    """Folgt auf den [FEHLER] eine [PHASE]-Zeile, ist der Fehler verlassen -> kein Alarm."""
    _companion_log(env, [
        _fehler_line(env, "Google Fotos wurde innerhalb von 72 Stunden nicht fertig. Es wurde nichts freigegeben."),
        _phase_line(env, "Sicherung wird erneut geprüft."),
    ])
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == []
    assert "companion_error" not in result["sent"]


def test_companion_fehler_entwarnung_nach_manueller_loesung(env):
    """Alarm bleibt aktiv, bis die App den Fehler per Phasenwechsel verlaesst."""
    _companion_log(env, [_fehler_line(env, "Google Fotos ist nicht installiert.")])
    records = []
    opener = _urlopen(records)
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=opener)
    assert result["sent"] == ["companion_error"]
    # Nutzer resettet die App; naechste Zeile ist ein Phasenwechsel.
    _companion_log(env, [
        _fehler_line(env, "Google Fotos ist nicht installiert."),
        _phase_line(env, "Überwachung läuft wieder."),
    ])
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=opener)
    assert result["cleared"] == ["companion_error"]
    assert "Entwarnung" in _text(records[1])
    assert result["active_count"] == 0


def test_bedienungshilfe_beendet_alarmiert_sofort(env):
    """[BEDIENUNGSHILFE] beendet ohne folgende Verbindung meldet sich (1.2.18)."""
    _companion_log(env, [
        _bedienung_line(env, "Bedienungshilfe verbunden."),
        _bedienung_line(env, "Bedienungshilfe beendet (onDestroy)."),
    ])
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == ["accessibility_error"]
    assert "Bedienungshilfe" in _text(records[0])
    assert "beendet" in _text(records[0])
    assert result["active_count"] == 1


def test_bedienungshilfe_poll_fehler_alarmiert(env):
    """Ausnahme im 5-s-Poll steht als [BEDIENUNGSHILFE] Fehler im Log und alarmiert."""
    _companion_log(env, [
        _bedienung_line(env, "Bedienungshilfe verbunden."),
        _bedienung_line(env, "Fehler in Poll (IllegalStateException: Fenster zu)."),
    ])
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == ["accessibility_error"]
    assert "Fehler in Poll" in _text(records[0])


def test_bedienungshilfe_nach_erholung_kein_alarm(env):
    """Folgt auf das Problem ein 'arbeitet wieder'/'verbunden', ist es behoben."""
    _companion_log(env, [
        _bedienung_line(env, "Bedienungshilfe wurde unterbrochen (onInterrupt)."),
        _bedienung_line(env, "Bedienungshilfe arbeitet wieder."),
    ])
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == []
    assert "accessibility_error" not in result["sent"]

    # Erneute Verbindung nach onDestroy loest den Alarm per Entwarnung auf.
    _companion_log(env, [
        _bedienung_line(env, "Bedienungshilfe beendet (onDestroy)."),
    ])
    opener = _urlopen(records)
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=opener)
    assert result["sent"] == ["accessibility_error"]
    _companion_log(env, [
        _bedienung_line(env, "Bedienungshilfe beendet (onDestroy)."),
        _bedienung_line(env, "Bedienungshilfe verbunden."),
    ])
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=opener)
    assert result["cleared"] == ["accessibility_error"]


def test_watchdog_alert_und_watcher_error_sind_sofort(env):
    _watchdog(env, "alert")
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == ["watchdog_alert"]
    assert "gesperrt" in _text(records[0])

    # Entwarnung, dann drei Fehler im Watch-Loop.
    (env.state / "photos-watchdog" / "photos-watchdog-status.json").unlink()
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["cleared"] == ["watchdog_alert"]
    assert "Entwarnung" in _text(records[1])

    result = evaluate_and_notify(env.cfg, consecutive_failures=3,
                                 now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == ["watcher_error"]
    assert "Fehler" in _text(records[2])


def test_cooldown_und_erinnerung(env):
    _staged(env, 10)
    records = []
    opener = _urlopen(records)
    assert "upload_stall" in evaluate_and_notify(
        env.cfg, now=env.now, urlopen=opener)["sent"]
    later = env.now + timedelta(hours=2)
    assert evaluate_and_notify(env.cfg, now=env.now, urlopen=opener)["sent"] == []
    assert evaluate_and_notify(env.cfg, now=later, urlopen=opener)["sent"] == []

    env.cfg["AlertRepeatHours"] = 1
    assert evaluate_and_notify(env.cfg, now=later, urlopen=opener)["sent"] == ["upload_stall"]
    assert len(records) == 2


def test_repeat_null_wartet_auf_entwarnung(env):
    env.cfg["AlertRepeatHours"] = 0
    records = []
    opener = _urlopen(records)
    _staged(env, 10)
    assert evaluate_and_notify(env.cfg, now=env.now, urlopen=opener)["sent"]
    assert evaluate_and_notify(env.cfg, now=env.now + timedelta(hours=30),
                               urlopen=opener)["sent"] == []
    assert len(records) == 1
    (env.state / "staged.json").unlink()
    assert evaluate_and_notify(env.cfg, now=env.now + timedelta(hours=30),
                               urlopen=opener)["cleared"] == ["upload_stall"]
    _staged(env, 11)
    assert evaluate_and_notify(env.cfg, now=env.now + timedelta(hours=31),
                               urlopen=opener)["sent"] == ["upload_stall"]
    assert len(records) == 3


def test_entwarnung_nur_nach_gesendetem_alarm(env):
    _watchdog(env, "alert")
    records = []
    opener = _urlopen(records)
    # Erster Lauf ohne URL: Alarm aktiv, aber nichts gesendet.
    env.cfg["NotifyUrl"] = ""
    evaluate_and_notify(env.cfg, now=env.now, urlopen=opener)
    env.cfg["NotifyUrl"] = "https://ntfy.sh/ppu-test"
    (env.state / "photos-watchdog" / "photos-watchdog-status.json").unlink()
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=opener)
    assert result["cleared"] == []
    assert records == []


def test_ntfy_versand_mit_umlauten_im_titel(env):
    records = []
    title_text = "Warnung: Pixel nicht erreichbar, bitte prüfen"
    ok, err = send_notification("https://ntfy.sh/ppu-test", title_text,
                                "Bitte Verbindung prüfen.", token="geheim",
                                urlopen=_urlopen(records))
    assert (ok, err) == (True, "")
    request = records[0]
    title = request.headers["Title"]
    assert title.isascii()
    raw, charset = decode_header(title)[0]
    assert (raw.decode(charset or "ascii") if isinstance(raw, bytes) else raw) == title_text
    assert request.headers["Priority"] == "high"
    assert request.headers["Tags"] == "warning"
    assert request.headers["Authorization"] == "Bearer geheim"
    assert request.data.decode("utf-8") == "Bitte Verbindung prüfen."


def test_telegram_versand_extrahiert_chat_id(env):
    records = []
    ok, _ = send_notification(
        "https://api.telegram.org/bot123:abc/sendMessage?chat_id=42",
        "Warnung", "Pixel offline", urlopen=_urlopen(records))
    assert ok
    request = records[0]
    assert "chat_id" not in urlsplit(request.full_url).query
    payload = json.loads(request.data)
    assert payload["chat_id"] == "42"
    assert "Warnung" in payload["text"] and "Pixel offline" in payload["text"]


@pytest.mark.parametrize("url", [
    "https://discord.com/api/webhooks/1/abc",
    "https://hooks.slack.com/services/T/B/X",
    "https://home.local/api/webhook/ppu",
    "https://example.org/hook?format=json",
])
def test_json_webhooks_enthalten_alle_felder(env, url):
    records = []
    ok, _ = send_notification(url, "Warnung", "Stillstand", kind="alert",
                              urlopen=_urlopen(records))
    assert ok
    payload = json.loads(records[0].data)
    assert payload["title"] == "Warnung" and payload["message"] == "Stillstand"
    assert payload["text"] == "Warnung\nStillstand"
    assert payload["content"] == "**Warnung**\nStillstand"
    assert payload["kind"] == "alert" and payload["priority"] == "high"


def test_sendefehler_wird_geloggt_und_nicht_sofort_wiederholt(env):
    records = []
    fail = OSError("ntfy down")
    result = evaluate_and_notify(env.cfg, consecutive_failures=3, now=env.now,
                                 urlopen=_urlopen(records, fail=fail))
    assert result["sent"] == []
    assert "ntfy down" in result["last_error"]
    assert len(records) == 1
    assert "[WARN]" in log_path().read_text(encoding="utf-8")

    # Cooldown von 15 Minuten: kein zweiter Versuch.
    evaluate_and_notify(env.cfg, consecutive_failures=3,
                        now=env.now + timedelta(minutes=5),
                        urlopen=_urlopen(records, fail=fail))
    assert len(records) == 1

    # Danach erneut versuchen; jetzt kommt der Erfolg an.
    later = env.now + timedelta(minutes=16)
    result = evaluate_and_notify(env.cfg, consecutive_failures=3, now=later,
                                 urlopen=_urlopen(records))
    assert "watcher_error" in result["sent"]
    assert result["last_error"] is None
    assert len(records) == 2


def test_testmeldung_und_ohne_url(env):
    records = []
    ok, err = send_test_notification(env.cfg, urlopen=_urlopen(records))
    assert ok and err == ""
    assert "Testmeldung" in _text(records[0])
    assert alert_summary(env.cfg)["active_count"] == 0
    ok, err = send_test_notification({"NotifyUrl": ""}, urlopen=_urlopen(records))
    assert not ok and "konfiguriert" in err
    assert len(records) == 1


def test_send_notification_faengt_url_fehler():
    ok, err = send_notification("nicht-eine-url", "Titel", "Text",
                                urlopen=lambda *a, **k: None)
    # Ungueltige URL darf den Watch-Loop nicht unterbrechen.
    assert ok is False and err


def test_frisches_companion_log_verhindert_pixel_offline_fehlalarm(env):
    """Lebt der Companion per Resilio (z. B. nach DHCP-IP-Wechsel), darf ADB-offline nicht warnen."""
    records = []
    log = env.control / "companion-log.txt"

    def tick(moment):
        wd_dir = env.state / "photos-watchdog"
        wd_dir.mkdir(exist_ok=True)
        (wd_dir / "photos-watchdog-status.json").write_text(json.dumps({
            "state": "offline", "message": "offline", "observedAt": moment.timestamp(),
        }), encoding="utf-8")
        log.write_text("ok\n", encoding="utf-8")
        mt = (moment - timedelta(seconds=30)).timestamp()
        os.utime(log, (mt, mt))
        return evaluate_and_notify(env.cfg, now=moment, urlopen=_urlopen(records))

    assert tick(env.now)["sent"] == []
    later = tick(env.now + timedelta(hours=8))
    assert later["sent"] == []
    assert later["active"] == []


def test_frischer_http_heartbeat_verhindert_pixel_offline_alarm(env):
    """Auch ohne Companion-Log belegt ein HTTP-Heartbeat, dass das Pixel lebt."""
    from app.companion_link import record_heartbeat

    records = []
    _watchdog(env, "offline")
    record_heartbeat({"phase": "Sicherung läuft"}, now=env.now - timedelta(minutes=2))

    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == []
    assert result["active"] == []
    assert records == []


def test_veralteter_http_heartbeat_alarmiert_weiter(env):
    """Ein Heartbeat aelter als die Stillstandsfrist ersetzt kein Lebenszeichen."""
    from app.companion_link import record_heartbeat

    records = []
    _watchdog(env, "offline")
    record_heartbeat({"phase": "Sicherung läuft"},
                     now=env.now - timedelta(hours=10))

    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert "pixel_offline" in result["sent"]
    assert "nicht messen (ADB)" in _text(records[0])


def test_katalog_offene_datei_loest_upload_stall_aus(env):
    """Auch ohne staged/due meldet eine wartende stabile Katalogdatei Stillstand."""
    from app import catalog_path
    records = []
    catalog_path().write_text(
        "Fingerprint,RelativePath,Size,LastWriteUtc,Stable,Sha256\n"
        "fp-cat-1,2026.12/a.jpg,100,2026-12-01T00:00:00+00:00,True,\n",
        encoding="utf-8",
    )
    assert evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))["sent"] == []
    result = evaluate_and_notify(env.cfg, now=env.now + timedelta(hours=7),
                                 urlopen=_urlopen(records))
    assert result["sent"] == ["upload_stall"]


def test_wenig_pixel_speicher_alarmiert(env):
    """Frisch gemessener freier Speicher unter Batchgroesse (Standard 5 GiB) alarmiert."""
    gib = 1024**3
    _companion_log(env, [_storage_line(env, free=1 * gib, total=64 * gib)])
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == ["pixel_storage_low"]
    text = _text(records[0])
    assert "Wenig Speicher auf dem Pixel" in text
    assert "Batchgröße: 5 GiB" in text


def test_veraltete_speichermessung_alarmiert_nicht(env):
    """Eine Messung aelter als STORAGE_STALE_SECONDS (1 h) zaehlt nicht mehr."""
    gib = 1024**3
    _companion_log(env, [_storage_line(env, free=1 * gib, total=64 * gib,
                                       minutes_old=90)])
    records = []
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=_urlopen(records))
    assert result["sent"] == []
    assert "pixel_storage_low" not in result["active"]


def test_speicher_entwarnung_wenn_wieder_platz(env):
    gib = 1024**3
    _companion_log(env, [_storage_line(env, free=1 * gib, total=64 * gib)])
    records = []
    opener = _urlopen(records)
    assert evaluate_and_notify(env.cfg, now=env.now, urlopen=opener)["sent"] == [
        "pixel_storage_low"]
    _companion_log(env, [
        _storage_line(env, free=1 * gib, total=64 * gib, minutes_old=1),
        _storage_line(env, free=20 * gib, total=64 * gib),
    ])
    result = evaluate_and_notify(env.cfg, now=env.now, urlopen=opener)
    assert result["cleared"] == ["pixel_storage_low"]
    assert result["active_count"] == 0
    assert "Entwarnung" in _text(records[1])


def test_aktiver_speicheralarm_flattert_nicht_im_doze(env):
    """Ein aktiver Speicheralarm bleibt bei 90 min Messluecke aktiv (kein Doze-Flapping)."""
    gib = 1024**3
    _companion_log(env, [_storage_line(env, free=1 * gib, total=64 * gib)])
    records = []
    opener = _urlopen(records)
    assert evaluate_and_notify(env.cfg, now=env.now, urlopen=opener)["sent"] == [
        "pixel_storage_low"]

    # 90 min spaeter ohne neuen Herzschlag: bleibt aktiv, keine Entwarnung.
    later = env.now + timedelta(minutes=90)
    res_hold = evaluate_and_notify(env.cfg, now=later, urlopen=opener)
    assert res_hold["cleared"] == []
    assert "pixel_storage_low" in res_hold["active"]

    # Erst nach mehr als 6 h ohne Messung wird die alte Speichermeldung verworfen.
    much_later = env.now + timedelta(hours=7)
    res_clear = evaluate_and_notify(env.cfg, now=much_later, urlopen=opener)
    assert res_clear["cleared"] == ["pixel_storage_low"]
