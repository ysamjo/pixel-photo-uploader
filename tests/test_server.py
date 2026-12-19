"""Statusseite: Zaehler, Knoepfe und Setup ohne SSH. Handlers sind ohne HTTP pruefbar."""
import pytest

from app import runner
from app.server import companion_lines, handle_request_sync, handle_setup, render_page


def _info(**over) -> dict:
    info = {
        "version": "3.3.12", "configured": True, "archive": "/data/archive",
        "catalog_files": 1234, "open_stable": 21, "open_bytes": 3221225472,
        "staged": 5, "completed": 900, "batch_gib": 5.0, "stable_seconds": 120,
        "rescan_minutes": 360, "deep_rescan_days": 7, "running": "", "pending": "",
        "completed_bytes": 49142109367, "completed_bytes_24h": 34068593739,
        "completed_24h": 3212, "unverified": 842, "unverified_due": 300, "blocked": 831,
        "completed_verified_bytes": 49142109367, "completed_verified_count": 900,
        "completed_assumed_bytes": 0, "completed_assumed_count": 0,
        "completed_verified_bytes_24h": 34068593739,
        "completed_assumed_bytes_24h": 0,
    }
    info.update(over)
    return info


def test_seite_zeigt_zaehler_beide_knoepfe_und_log():
    html = render_page(_info(), log_lines=["2026-09-23 12:00:00 [OK] Catalog: 1 files"])
    assert "1.234" in html and "21" in html and "3,00 GiB" in html
    assert 'value="deep"' in html
    assert "Sync jetzt" in html and "Vollabgleich" in html
    assert "Catalog: 1 files" in html


def test_zaehler_sind_deutsch_formatiert():
    html = render_page(_info(catalog_files=178104, open_stable=172543,
                             open_bytes=1594536093406))
    assert "178.104" in html and "172.543" in html
    assert "1.485,03 GiB" in html
    assert "45,77 GiB</b>belegt hochgeladen" in html
    assert "31,73 GiB</b>belegt in den letzten 24 h" in html
    assert "842" in html and "300 retry-bereit" in html and "831" in html
    assert "178104" not in html and "1485.03 GiB" not in html


def test_angenommene_dateien_zaehlen_nicht_als_hochgeladen():
    """\"Assumed completed\" ohne Rueckbeleg muss getrennt von belegten Uploads stehen."""
    html = render_page(_info(
        completed_verified_bytes=155584 * 1024**2 * 1000,
        completed_verified_count=15584,
        completed_assumed_bytes=39850 * 1024**2 * 100,
        completed_assumed_count=45156,
        completed_verified_bytes_24h=1024**3,
        completed_assumed_bytes_24h=2 * 1024**3,
    ))
    assert "belegt hochgeladen" in html and "nur angenommen" in html
    assert "15.584 Dateien mit Rückbeleg" in html
    assert "45.156 Dateien ohne Beleg" in html
    assert "2,00 GiB davon angenommen" in html


def test_nachtbilanz_zeigt_nur_erfolgsbelege_als_upload():
    night = {"receipt_bytes": 2 * 1024**3, "receipt_count": 1234,
             "duplicate_bytes": 1024**3, "ongoing": False}
    html = render_page(_info(night=night))
    assert "2,00 GiB</b>letzte Nacht (22–08 Uhr Berlin)" in html
    assert "1.234 Dateien mit Pixel-Erfolgsbeleg; 1,00 GiB Duplikate separat" in html
    assert "diese Nacht bisher" in render_page(_info(night={**night, "ongoing": True}))


def test_seite_ohne_config_bietet_setup_an(tmp_path):
    html = render_page({"configured": False, "hint": "Noch nicht eingerichtet"})
    assert 'name="SourceRoot"' in html and 'name="StagingRoot"' in html
    assert "Noch nicht eingerichtet" in html


def test_abgelehntes_setup_erscheint_auf_der_seite():
    html = render_page(_info(),
                       message="Folders 'InboxRoot' and 'SourceRoot' must not be equal or nested")
    assert "must not be equal or nested" in html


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


def test_pixel_protok_showt_auf_der_seite_und_escapt(tmp_path):
    control = tmp_path / "control"
    control.mkdir()
    (control / "companion-log.txt").write_text(
        "Kein Bestaetigungsknopf <img src=x onerror=alert(1)>\n", encoding="utf-8")
    html = render_page(_info(), companion_lines=companion_lines(str(control)))
    assert "Pixel meldet" in html
    assert "Kein Bestaetigungsknopf" in html
    assert "<img" not in html


def test_pixel_protok_kuerzt_zeit_und_fasst_wiederholungen_zusammen():
    from app.server import compact_companion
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


def test_pixel_protok_zeigt_phasen_und_fehler_gefiltert(tmp_path):
    control = tmp_path / "control"
    control.mkdir()
    (control / "companion-log.txt").write_text(
        "2026-10-23 08:01:02  [PHASE] Überwachung gestartet.\n"
        "2026-10-23 08:01:32  Kein Bestätigungsknopf.\n"
        "2026-10-23 08:02:02  [FEHLER] Fotos hängt.\n"
        "2026-10-23 08:03:02  [BEDIENUNGSHILFE] Bedienungshilfe beendet (onDestroy).\n",
        encoding="utf-8")
    html = render_page(_info(), companion_lines=companion_lines(str(control)))
    assert "Phasen und Fehler" in html
    assert "[FEHLER] Fotos hängt." in html
    assert "[BEDIENUNGSHILFE] Bedienungshilfe beendet (onDestroy)." in html
    assert html.count("Kein Bestätigungsknopf.") == 1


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


def test_seite_ohne_pixel_protok_nennt_keine_leere_grouppe():
    html = render_page(_info())
    assert "Pixel meldet" not in html


@pytest.fixture
def client(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from app.server import create_app
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path / "state"))
    return TestClient(create_app())


def test_routes_ohne_config(client, tmp_path):
    assert client.get("/").status_code == 200
    status = client.get("/api/status").json()
    assert status["configured"] is False
    assert client.get("/api/log").status_code == 200


def test_setup_ueber_http_und_bitte_danach(client, tmp_path):
    form = {
        "DropboxRoot": "", "InboxRoot": "", "SourceRoot": str(tmp_path / "archive"),
        "StagingRoot": str(tmp_path / "staging"), "ControlRoot": str(tmp_path / "control"),
        "BatchGiB": "5", "StableSeconds": "120", "RescanMinutes": "360",
        "DeepRescanDays": "7",
    }
    page = client.post("/api/setup", data=form)
    assert page.status_code == 200
    assert "Eingerichtet" in page.text
    status = client.get("/api/status").json()
    assert status["configured"] is True
    assert status["night"]["timezone"] == "Europe/Berlin"
    assert status["night"]["receipt_count"] == 0

    queued = client.post("/api/sync", data={"kind": "deep"}, follow_redirects=False)
    assert queued.status_code == 303 and queued.headers["location"] == "/"
    assert runner.pending_request() == "deep"
    assert "Vollabgleich eingereiht" in client.get("/").text


def test_eingabe_wird_escapiert_und_beibehalten(client, tmp_path):
    page = client.post("/api/setup", data={
        "SourceRoot": "</title><img src=x onerror=alert(1)>", "StagingRoot": "",
        "ControlRoot": ""})
    assert page.status_code == 200
    assert "<img" not in page.text
    assert "&lt;img" in page.text
    assert "StagingRoot is required" in page.text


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


def test_setup_und_status_zeigen_benachrichtigungsfelder():
    html = render_page(_info())
    for name in ("NotifyUrl", "NotifyToken", "AlertStallHours", "AlertRepeatHours"):
        assert f'name="{name}"' in html
    assert "Testmeldung senden" in html
    assert 'action="/api/notify/test"' in html


def test_warnbanner_bei_aktiven_alarmen():
    alerts = {
        "configured": False, "active_count": 1, "active": ["upload_stall"],
        "details": {"upload_stall": {"message": "Stillstand: seit 8 h kein Beleg"}},
    }
    html = render_page(_info(alerts=alerts))
    assert "Warnung: der Upload braucht Aufmerksamkeit" in html
    assert "Stillstand: seit 8 h kein Beleg" in html
    assert "NotifyUrl" in html
    assert "alert-banner" in html
    assert "Warnung: der Upload" not in render_page(_info())


def test_warnbanner_escapt_alarmtexte():
    alerts = {"configured": True, "active_count": 1, "active": ["watchdog_alert"],
              "details": {"watchdog_alert": {"message": "<img src=x onerror=alert(1)>"}}}
    html = render_page(_info(alerts=alerts))
    assert "&lt;img" in html and "<img" not in html


def test_status_und_warnbanner_aus_gespeichertem_zustand(client, tmp_path, monkeypatch):
    import json
    from app import alert_state_path

    form = {
        "SourceRoot": str(tmp_path / "archive"), "StagingRoot": str(tmp_path / "staging"),
        "ControlRoot": str(tmp_path / "control"), "NotifyUrl": "https://ntfy.sh/ppu",
        "AlertStallHours": "6", "AlertRepeatHours": "24",
    }
    assert client.post("/api/setup", data=form).status_code == 200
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
    assert "Stillstand: kein Beleg" in client.get("/").text
    assert client.get("/api/status").json()["alerts"]["active"] == ["upload_stall"]


def test_testmeldung_ueber_http(client, tmp_path, monkeypatch):
    from app.server import handle_setup

    result = handle_setup({
        "SourceRoot": str(tmp_path / "archive"), "StagingRoot": str(tmp_path / "staging"),
        "ControlRoot": str(tmp_path / "control"), "NotifyUrl": "https://ntfy.sh/ppu",
    })
    assert result["ok"], result["message"]
    calls = []
    monkeypatch.setattr("app.server.send_test_notification",
                        lambda cfg, **kw: (calls.append(cfg), (True, ""))[1])
    page = client.post("/api/notify/test")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "Testmeldung gesendet." in page.text
    assert len(calls) == 1
    assert client.post("/api/notify/test",
                       headers={"Accept": "application/json"}).json() == {
        "ok": True, "message": "Testmeldung gesendet."}

    monkeypatch.setattr("app.server.send_test_notification",
                        lambda cfg, **kw: (False, "ntfy down"))
    assert "fehlgeschlagen: ntfy down" in client.post("/api/notify/test").text


def test_healthz_meldet_ok(client):
    from app import APP_VERSION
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
    assert client.post("/api/setup", data=form).status_code == 200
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


def test_dashboard_route_und_statische_assets(client):
    home = client.get("/")
    assert home.status_code == 200
    assert 'href="/dashboard"' in home.text

    dash = client.get("/dashboard")
    assert dash.status_code == 200
    assert "Pixel Photo Uploader" in dash.text
    assert "/static/dashboard.css" in dash.text
    assert "/static/dashboard.js" in dash.text

    css = client.get("/static/dashboard.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]
    assert "color-scheme: light dark" in css.text

    js = client.get("/static/dashboard.js")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]

    assert client.get("/static/unknown.js").status_code == 404
    assert client.get("/static/..%2Fserver.py").status_code == 404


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
