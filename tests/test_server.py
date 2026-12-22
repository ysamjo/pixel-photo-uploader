"""Modernes Dashboard unter /, API-Status, Setup, Alarme und Sync-Endpunkte."""
import pytest

from app import APP_VERSION, runner
from app.server import (SETUP_DEFAULTS, compact_companion, companion_lines,
                        handle_request_sync, handle_setup)


def test_setup_form_hinterlaesst_keine_halbe_config(tmp_path, monkeypatch):
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "state").mkdir(parents=True)
    bad = handle_setup({"SourceRoot": "", "StagingRoot": "", "ControlRoot": ""})
    assert "required" in bad["message"]
    assert not (tmp_path / "state" / "config.json").exists()

    good = handle_setup({
        "DropboxRoot": "", "InboxRoot": "", "SourceRoot": str(tmp_path / "archive"),
        "StagingRoot": str(tmp_path / "staging"), "ControlRoot": str(tmp_path / "control"),
        "BatchGiB": "5", "StableSeconds": "120", "RescanMinutes": "360", "DeepRescanDays": "7",
    })
    assert good["message"].startswith("Eingerichtet")


def test_synchronisationsbitte_landet_beim_watcher(tmp_path, monkeypatch):
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path))
    handle_request_sync({"kind": "deep"})
    assert runner.pending_request() == "deep"
    handle_request_sync({})
    assert runner.pending_request() == "sync"


def test_pixel_protok_liest_die_letzten_zeilen(tmp_path):
    control = tmp_path / "control"
    assert companion_lines(str(control)) == []
    control.mkdir()
    (control / "companion-log.txt").write_text("a\nb\nc\n", encoding="utf-8")
    assert companion_lines(str(control), limit=2) == ["b", "c"]


def test_pixel_protok_kuerzt_zeit_und_fasst_wiederholungen_zusammen():
    lines = [
        "2026-10-23 08:01:02  Überwachung gestartet.",
        "2026-10-23 08:01:32  Kein Bestätigungsknopf.",
        "2026-10-23 08:02:02  Kein Bestätigungsknopf.",
        "2026-10-23 08:02:32  Kein Bestätigungsknopf.",
        "2026-10-23 08:03:02  Fertig.",
    ]
    assert compact_companion(lines) == [
        "08:01:02  Überwachung gestartet.",
        "08:01:32  Kein Bestätigungsknopf.  (x 3)",
        "08:03:02  Fertig.",
    ]


def test_routine_herzschlaege_fallen_aus_der_anzeige(tmp_path):
    # WorkManager-Lebenszeichen alle 15 min wuerden sonst die Anzeige fuellen;
    # Abweichungen (fehlende Bedienungshilfe) bleiben sichtbar.
    control = tmp_path / "control"
    control.mkdir()
    (control / "companion-log.txt").write_text(
        "2026-10-23 08:00:02  [LEBENSZEICHEN] WorkManager: Überwachung läuft.\n"
        "2026-10-23 08:15:02  [LEBENSZEICHEN] WorkManager: Überwachung läuft.\n"
        "2026-10-23 08:16:02  [PHASE] Überwachung gestartet.\n"
        "2026-10-23 08:30:02  [LEBENSZEICHEN] WorkManager: Überwachung läuft, aber Bedienungshilfe fehlt – App öffnen.\n",
        encoding="utf-8")
    lines = companion_lines(str(control), limit=15)
    assert lines == [
        "2026-10-23 08:16:02  [PHASE] Überwachung gestartet.",
        "2026-10-23 08:30:02  [LEBENSZEICHEN] WorkManager: Überwachung läuft, aber Bedienungshilfe fehlt – App öffnen.",
    ]


@pytest.fixture
def client(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from app.server import create_app
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path / "state"))
    return TestClient(create_app())


def test_root_liefert_modernes_dashboard_und_dashboard_leitet_weiter(client):
    home = client.get("/")
    assert home.status_code == 200
    assert "text/html" in home.headers["content-type"]
    assert home.headers.get("cache-control") == "no-cache"
    html = home.text
    assert "Pixel Photo Uploader" in html
    assert "/static/dashboard.css" in html
    assert "/static/dashboard.js" in html

    # Keine alten Fallback-Links oder Selbstverweise
    assert "Klassische Statusseite öffnen" not in html
    assert "bleibt jederzeit unter" not in html
    assert 'href="/dashboard"' not in html
    assert 'href="/"' not in html

    # Alle nachgezogenen Kennzahlen und Abschnitte
    assert "Abgeschlossen gesamt" in html
    assert 'id="px-completed"' in html
    assert 'id="px-24h"' in html
    assert 'id="px-24h-assumed"' in html
    assert "ohne Beleg, Archiv-Kopie bleibt" in html
    assert "Letzte Nacht (22–08 Uhr Berlin)" in html
    assert "Einstellungen &amp; Pfade" in html
    for elem_id in (
        "cfg-rescan", "cfg-deep-rescan", "cfg-stable", "cfg-timeout",
        "cfg-archive", "cfg-staging", "cfg-control",
    ):
        assert f'id="{elem_id}"' in html

    # Setup-Felder inkl. Benachrichtigungen und Vinted-Gate
    for name in (
        "SourceRoot", "StagingRoot", "ControlRoot", "NotifyUrl", "NotifyToken",
        "AlertStallHours", "AlertRepeatHours", "VintedGateUrl", "VintedGateToken",
        "VintedRoot",
    ):
        assert f'name="{name}"' in html

    redirect = client.get("/dashboard", follow_redirects=False)
    assert redirect.status_code == 307
    assert redirect.headers["location"] == "/"

    css = client.get("/static/dashboard.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]
    assert "color-scheme: light dark" in css.text

    js = client.get("/static/dashboard.js")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]
    for snippet in (
        "davon angenommen",
        "22–08 Uhr Berlin",
        'px-completed',
        'px-24h-assumed',
        'cfg-rescan',
        'cfg-deep-rescan',
        'cfg-stable',
        'cfg-timeout',
        'cfg-archive',
        'cfg-staging',
        'cfg-control',
        "de-DE",
    ):
        assert snippet in js.text

    assert client.get("/static/unknown.js").status_code == 404
    assert client.get("/static/..%2Fserver.py").status_code == 404


def test_routes_ohne_config_enthalten_setup_defaults_und_watchdog(client, tmp_path):
    assert client.get("/").status_code == 200
    status = client.get("/api/status").json()
    assert status["version"] == APP_VERSION
    assert status["configured"] is False
    assert status["setup"] == SETUP_DEFAULTS
    assert status["photos_watchdog"]["state"] == "unavailable"
    assert "hint" in status
    assert client.get("/api/log").status_code == 200


def test_setup_ueber_http_und_bitte_danach(client, tmp_path):
    form = {
        "DropboxRoot": "", "InboxRoot": "", "SourceRoot": str(tmp_path / "archive"),
        "StagingRoot": str(tmp_path / "staging"), "ControlRoot": str(tmp_path / "control"),
        "BatchGiB": "5", "StableSeconds": "120", "RescanMinutes": "360",
        "DeepRescanDays": "7",
    }
    resp = client.post("/api/setup", data=form, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"

    status = client.get("/api/status").json()
    assert status["configured"] is True
    assert status["completed"] == 0
    assert status["completed_assumed_bytes_24h"] == 0
    assert status["archive"] == str(tmp_path / "archive")
    assert status["staging"] == str(tmp_path / "staging")
    assert status["control"] == str(tmp_path / "control")
    assert status["rescan_minutes"] == 360
    assert status["deep_rescan_days"] == 7
    assert status["stable_seconds"] == 120
    assert status["backup_timeout_hours"] == 24
    assert status["night"]["timezone"] == "Europe/Berlin"
    assert status["night"]["receipt_count"] == 0

    queued = client.post("/api/sync", data={"kind": "deep"}, follow_redirects=False)
    assert queued.status_code == 303 and queued.headers["location"] == "/"
    assert runner.pending_request() == "deep"
    assert client.get("/api/status").json()["pending"] == "deep"


def test_fehlerhaftes_setup_reflektiert_kein_html(client):
    resp = client.post(
        "/api/setup",
        data={
            "SourceRoot": "</title><img src=x onerror=alert(1)>",
            "StagingRoot": "",
            "ControlRoot": "",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    assert "<img" not in client.get("/").text

    json_resp = client.post(
        "/api/setup",
        data={
            "SourceRoot": "</title><img src=x onerror=alert(1)>",
            "StagingRoot": "",
            "ControlRoot": "",
        },
        headers={"Accept": "application/json"},
    )
    assert json_resp.status_code == 200
    assert json_resp.json()["ok"] is False
    assert "StagingRoot is required" in json_resp.json()["message"]


def test_watchdog_status_ist_frisch_und_enthaelt_keine_rohen_adb_fehler(tmp_path, monkeypatch):
    import json
    from app.server import watchdog_status
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path))
    monkeypatch.setattr("app.server.time.time", lambda: 1000)
    d = tmp_path / "photos-watchdog"
    d.mkdir()
    p = d / "photos-watchdog-status.json"
    p.write_text(json.dumps({"state": "offline", "message": "Pixel nicht erreichbar", "observedAt": 990, "error": "internal command"}))
    assert watchdog_status() == {"state": "offline", "message": "Pixel nicht erreichbar", "observedAt": 990}
    p.write_text(json.dumps({"observedAt": 1}))
    assert watchdog_status()["state"] == "stale"
    p.write_text('[]')
    assert watchdog_status()["state"] == "unavailable"


def test_status_und_alarme_aus_gespeichertem_zustand(client, tmp_path):
    import json
    from app import alert_state_path

    form = {
        "SourceRoot": str(tmp_path / "archive"), "StagingRoot": str(tmp_path / "staging"),
        "ControlRoot": str(tmp_path / "control"), "NotifyUrl": "https://ntfy.sh/ppu",
        "AlertStallHours": "6", "AlertRepeatHours": "24",
    }
    resp = client.post("/api/setup", data=form, headers={"Accept": "application/json"})
    assert resp.status_code == 200 and resp.json()["ok"] is True
    status = client.get("/api/status").json()
    assert status["setup"]["NotifyUrl"] == "https://ntfy.sh/ppu"
    assert status["setup"]["AlertStallHours"] == "6"
    assert status["alerts"]["configured"] is True
    assert status["alerts"]["active_count"] == 0

    alert_state_path().write_text(json.dumps({
        "alerts": {"upload_stall": {"active": True, "since": None,
                                    "last_sent": None, "last_error": None,
                                    "message": "Stillstand: kein Beleg"}}
    }), encoding="utf-8")
    alerts = client.get("/api/status").json()["alerts"]
    assert alerts["active"] == ["upload_stall"]
    assert alerts["details"]["upload_stall"]["message"] == "Stillstand: kein Beleg"


def test_testmeldung_ueber_http(client, tmp_path, monkeypatch):
    result = handle_setup({
        "SourceRoot": str(tmp_path / "archive"), "StagingRoot": str(tmp_path / "staging"),
        "ControlRoot": str(tmp_path / "control"), "NotifyUrl": "https://ntfy.sh/ppu",
    })
    assert result["ok"], result["message"]
    calls = []
    monkeypatch.setattr("app.server.send_test_notification",
                        lambda cfg, **kw: (calls.append(cfg), (True, ""))[1])
    redirect = client.post("/api/notify/test", follow_redirects=False)
    assert redirect.status_code == 303
    assert redirect.headers["location"] == "/"
    assert len(calls) == 1
    assert client.post("/api/notify/test",
                       headers={"Accept": "application/json"}).json() == {
        "ok": True, "message": "Testmeldung gesendet."}

    monkeypatch.setattr("app.server.send_test_notification",
                        lambda cfg, **kw: (False, "ntfy down"))
    assert client.post("/api/notify/test",
                       headers={"Accept": "application/json"}).json() == {
        "ok": False, "message": "Testmeldung fehlgeschlagen: ntfy down"}


def test_healthz_meldet_ok(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "version": APP_VERSION}


def test_notify_token_nicht_im_klartext_und_ungueltige_stunden_sicher(client, tmp_path):
    from app.config import load_config, save_config_atomic

    form = {
        "SourceRoot": str(tmp_path / "archive"), "StagingRoot": str(tmp_path / "staging"),
        "ControlRoot": str(tmp_path / "control"), "NotifyUrl": "https://ntfy.sh/ppu",
        "NotifyToken": "top-secret-token",
    }
    resp = client.post("/api/setup", data=form, headers={"Accept": "application/json"})
    assert resp.status_code == 200 and resp.json()["ok"] is True
    status = client.get("/api/status").json()
    assert status["setup"]["NotifyToken"] == ""
    assert status["setup"]["NotifyTokenSet"] is True
    page_html = client.get("/").text
    assert "top-secret-token" not in page_html
    assert 'type="password" name="NotifyToken"' in page_html

    cfg = load_config()
    cfg["AlertStallHours"] = "6h"
    save_config_atomic(cfg)
    status2 = client.get("/api/status").json()
    assert status2["configured"] is True
    assert status2["setup"]["AlertStallHours"] == "6"


def test_sync_und_setup_liefern_json_bei_accept_header(client, tmp_path):
    bad = client.post(
        "/api/setup",
        data={"SourceRoot": "", "StagingRoot": "", "ControlRoot": ""},
        headers={"Accept": "application/json"},
    )
    assert bad.status_code == 200
    assert bad.json()["ok"] is False

    good = client.post(
        "/api/setup",
        data={
            "SourceRoot": str(tmp_path / "archive"),
            "StagingRoot": str(tmp_path / "staging"),
            "ControlRoot": str(tmp_path / "control"),
        },
        headers={"Accept": "application/json"},
    )
    assert good.status_code == 200
    assert good.json()["ok"] is True

    sync = client.post(
        "/api/sync",
        data={"kind": "sync"},
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )
    assert sync.status_code == 200
    assert sync.json()["ok"] is True
    assert sync.json()["kind"] == "sync"


def test_api_dashboard_endpoint_ohne_und_mit_daten(client, tmp_path):
    from datetime import datetime, timezone
    from app import completed_path
    from app.night_report import RECEIPT_REASON
    from app.store import append_blocked, upsert_unverified

    unconf = client.get("/api/dashboard").json()
    assert unconf["configured"] is False
    assert unconf["issues"] == []

    control = tmp_path / "control"
    control.mkdir()
    now_local = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    (control / "companion-log.txt").write_text(
        f"{now_local}  [LEBENSZEICHEN] WorkManager: Überwachung läuft. [SPEICHER frei=10737418240 gesamt=25769803776]\n"
        f"{now_local}  [PHASE] Überwachung gestartet.\n",
        encoding="utf-8",
    )
    assert client.post(
        "/api/setup",
        data={
            "SourceRoot": str(tmp_path / "archive"),
            "StagingRoot": str(tmp_path / "staging"),
            "ControlRoot": str(control),
        },
        headers={"Accept": "application/json"},
    ).json()["ok"] is True

    now_iso = datetime.now(timezone.utc).isoformat()
    completed_path().write_text(
        "Fingerprint,Sha256,RelativePath,Size,CompletedUtc,Reason\n"
        f"fp1,h1,2026.12/a.jpg,1073741824,{now_iso},{RECEIPT_REASON}\n",
        encoding="utf-8",
    )
    append_blocked(
        [{"Fingerprint": "fp2", "RelativePath": "2026.12/b.jpg", "Size": 100}],
        reason="Zu groß",
    )
    upsert_unverified(
        [{"Fingerprint": "fp3", "RelativePath": "2026.12/c.jpg", "Size": 200}],
        reason="Kein Beleg",
    )

    data = client.get("/api/dashboard").json()
    assert len(data["days"]) == 30
    assert sum(data["days"].values()) == 1073741824
    assert sum(data["days_count"].values()) == 1
    assert data["storage"]["free_bytes"] == 10737418240
    assert data["storage"]["total_bytes"] == 25769803776
    assert [i["status"] for i in data["issues"]] == ["Blockiert", "Unbestätigt"]
    assert any("[PHASE] Überwachung gestartet." in line for line in data["companion"]["important"])


def test_companion_http_link_endpunkte(client):
    assert client.post("/api/companion/heartbeat", content=b"not-json").status_code == 400
    assert client.post("/api/companion/heartbeat", content=b"x" * 70000).status_code == 413
    assert client.post("/api/companion/command", data={"action": "diagnose"}).status_code == 415
    assert client.post("/api/companion/command", json={"action": "rm_rf"}).status_code == 400

    cmd_resp = client.post("/api/companion/command", json={"action": "diagnose"})
    assert cmd_resp.status_code == 200
    cmd_id = cmd_resp.json()["command"]["id"]
    assert cmd_resp.json()["command"]["status"] == "pending"

    hb = client.post(
        "/api/companion/heartbeat",
        json={
            "app_version": "1.2.20",
            "phase": "WAIT_BACKUP",
            "wifi_ip": "192.168.178.53",
            "battery_pct": 98,
            "charging": True,
            "accessibility_enabled": True,
            "storage_free_bytes": 12 * 1024**3,
            "storage_total_bytes": 24 * 1024**3,
        },
    )
    assert hb.status_code == 200
    body = hb.json()
    assert body["ok"] is True
    assert body["commands"] == [{"id": cmd_id, "action": "diagnose"}]

    hb2 = client.post(
        "/api/companion/heartbeat",
        json={
            "app_version": "1.2.20",
            "phase": "WAIT_BACKUP",
            "results": [{"id": cmd_id, "ok": True, "message": "Alles ok"}],
        },
    )
    assert hb2.status_code == 200
    assert hb2.json()["commands"] == []

    summary = client.get("/api/companion/link").json()
    assert summary["online"] is True
    assert summary["last_heartbeat"]["wifi_ip"] == "192.168.178.53"
    assert summary["commands"][0]["status"] == "done"
    assert summary["commands"][0]["result"] == "Alles ok"
