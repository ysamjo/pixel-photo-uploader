"""Dashboard-Daten: Speichermessung, Tagesstatistik, Probleme, Companion-Filter."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app import blocked_path, completed_path, unverified_path
from app.companion_link import record_heartbeat
from app.dashboard import (STORAGE_STALE_SECONDS, daily_verified_uploads,
                           dashboard_report, latest_pixel_storage, problem_files)
from app.night_report import ASSUMED_PREFIX, DUPLICATE_REASON, RECEIPT_REASON

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
GIB = 1024**3


@pytest.fixture
def env(tmp_path, monkeypatch):
    state = tmp_path / "state"
    control = tmp_path / "control"
    state.mkdir()
    control.mkdir()
    monkeypatch.setenv("PPU_STATE_DIR", str(state))
    return SimpleNamespace(state=state, control=control)


def _local_line(moment, body):
    local = moment.astimezone(BERLIN)
    return f"{local:%Y-%m-%d %H:%M:%S}  {body}"


def _storage_line(moment, free, total):
    return _local_line(moment, f"Upload läuft  [SPEICHER frei={free} gesamt={total}]")


def _write_log(env, lines):
    (env.control / "companion-log.txt").write_text(
        "\n".join(lines) + "\n", encoding="utf-8")


def test_latest_pixel_storage_frisch(env):
    moment = NOW - timedelta(minutes=10)
    _write_log(env, [_storage_line(moment, 1 * GIB, 2 * GIB)])
    result = latest_pixel_storage(env.control, now=NOW)
    assert result == {
        "free_bytes": 1 * GIB,
        "total_bytes": 2 * GIB,
        "observed_at": moment.isoformat(),
        "observed_epoch_ms": int(moment.timestamp() * 1000),
        "stale": False,
    }


def test_latest_pixel_storage_veraltet_und_zukunft_gekappt(env):
    old = NOW - timedelta(seconds=STORAGE_STALE_SECONDS + 60)
    _write_log(env, [_storage_line(old, 1 * GIB, 2 * GIB)])
    assert latest_pixel_storage(env.control, now=NOW)["stale"] is True

    future = NOW + timedelta(hours=2)
    _write_log(env, [_storage_line(future, 1 * GIB, 2 * GIB)])
    result = latest_pixel_storage(env.control, now=NOW)
    assert result["observed_at"] == NOW.isoformat()
    assert result["stale"] is False


def test_latest_pixel_storage_ignoriert_ungueltig_und_nimmt_letzten_gueltigen(env):
    assert latest_pixel_storage(env.control, now=NOW) is None

    valid = NOW - timedelta(minutes=5)
    _write_log(env, [
        _storage_line(valid, 1000, 2000),
        _storage_line(NOW - timedelta(minutes=4), 100, 0),
        _storage_line(NOW - timedelta(minutes=3), 300, 200),
        "kaputte Zeile ohne Speicher",
    ])
    result = latest_pixel_storage(env.control, now=NOW)
    assert result["free_bytes"] == 1000
    assert result["total_bytes"] == 2000
    assert result["observed_at"] == valid.isoformat()


def test_http_speicher_ueberstimmt_aelteres_log(env):
    # Log meldet 1 GiB frei, der HTTP-Heartbeat ist neuer und meldet 3 GiB.
    http_moment = NOW - timedelta(minutes=2)
    _write_log(env, [_storage_line(NOW - timedelta(minutes=20), 1 * GIB, 64 * GIB)])
    record_heartbeat({"storage_free_bytes": 3 * GIB,
                      "storage_total_bytes": 64 * GIB}, now=http_moment)

    assert latest_pixel_storage(env.control, now=NOW) == {
        "free_bytes": 3 * GIB,
        "total_bytes": 64 * GIB,
        "observed_at": http_moment.isoformat(),
        "observed_epoch_ms": int(http_moment.timestamp() * 1000),
        "stale": False,
    }

    # Ein aelterer Heartbeat darf die frischere Log-Messung nicht verdraengen.
    record_heartbeat({"storage_free_bytes": 2 * GIB,
                      "storage_total_bytes": 64 * GIB},
                     now=NOW - timedelta(minutes=40))
    assert latest_pixel_storage(env.control, now=NOW)["free_bytes"] == 1 * GIB

    # Ohne Log bleibt der HTTP-Wert alleinige Quelle.
    (env.control / "companion-log.txt").unlink()
    assert latest_pixel_storage(env.control, now=NOW)["free_bytes"] == (
        2 * GIB)


def test_http_heartbeat_ohne_log_liefert_speicher(env):
    assert latest_pixel_storage(env.control, now=NOW) is None
    moment = NOW - timedelta(minutes=1)
    record_heartbeat({"storage_free_bytes": 4 * GIB,
                      "storage_total_bytes": 8 * GIB}, now=moment)
    assert latest_pixel_storage(env.control, now=NOW)["free_bytes"] == 4 * GIB


def test_daily_verified_uploads_zaehlt_nur_echte_belege(env):
    boundary = datetime(2026, 12, 17, 23, 30, tzinfo=timezone.utc)  # 00:30 Berlin
    rows = [
        ("a", "a.jpg", 100, boundary, RECEIPT_REASON),  # heute (Berlin)
        ("b", "b.jpg", 200, NOW - timedelta(days=1), RECEIPT_REASON),  # gestern
        ("c", "c.jpg", 300, NOW - timedelta(hours=2), DUPLICATE_REASON),
        ("d", "d.jpg", 400, NOW - timedelta(hours=3), f"{ASSUMED_PREFIX} after retries"),
        ("e", "e.jpg", 500, NOW - timedelta(days=40), RECEIPT_REASON),
    ]
    lines = ["Fingerprint,Sha256,RelativePath,Size,CompletedUtc,Reason"]
    for fp, path, size, stamp, reason in rows:
        lines.append(f"{fp},,{path},{size},{stamp.isoformat()},{reason}")
    lines.append(f"f,,f.jpg,600,nicht-ein-datum,{RECEIPT_REASON}")
    completed_path().write_text("\n".join(lines) + "\n", encoding="utf-8")

    bytes_by_day, count_by_day = daily_verified_uploads(days=3, now=NOW)
    assert list(bytes_by_day) == ["2026-12-16", "2026-12-17", "2026-12-18"]
    assert list(count_by_day) == ["2026-12-16", "2026-12-17", "2026-12-18"]
    assert bytes_by_day == {"2026-12-16": 0, "2026-12-17": 200, "2026-12-18": 100}
    assert count_by_day == {"2026-12-16": 0, "2026-12-17": 1, "2026-12-18": 1}


def test_daily_verified_uploads_ohne_ledger_ist_null(env):
    bytes_by_day, count_by_day = daily_verified_uploads(days=2, now=NOW)
    assert bytes_by_day == {"2026-12-17": 0, "2026-12-18": 0}
    assert count_by_day == {"2026-12-17": 0, "2026-12-18": 0}
    assert daily_verified_uploads(days=0, now=NOW) == ({}, {})


def test_problem_files_sortierung_und_felder(env):
    blocked_path().write_text(
        "Fingerprint,Sha256,RelativePath,Size,BatchId,StagedUtc,BlockedUtc,Reason\n"
        "f1,,alt.jpg,10,b1,,2026-12-10T00:00:00+00:00,alt\n"
        "f2,,neu.jpg,20,b2,,2026-12-17T00:00:00+00:00,neu\n",
        encoding="utf-8")
    unverified_path().write_text(
        "Fingerprint,Sha256,RelativePath,Size,FirstUnverifiedUtc,LastAttemptUtc,"
        "RetryAfterUtc,Attempts,Reason\n"
        "f3,,b.jpg,30,2026-12-01T00:00:00+00:00,,2026-12-20T00:00:00+00:00,2,offen\n"
        "f4,,a.jpg,40,2026-12-02T00:00:00+00:00,,2026-12-19T00:00:00+00:00,1,offen\n"
        "f5,,c.jpg,50,2026-12-03T00:00:00+00:00,,2026-12-19T00:00:00+00:00,3,offen\n",
        encoding="utf-8")

    issues = problem_files()
    assert [item["path"] for item in issues] == [
        "neu.jpg", "alt.jpg", "a.jpg", "c.jpg", "b.jpg"]
    assert issues[0] == {
        "status": "Blockiert", "path": "neu.jpg", "reason": "neu",
        "retry": "", "since": "2026-12-17T00:00:00+00:00",
        "size": 20, "attempts": 0,
    }
    assert issues[2] == {
        "status": "Unbestätigt", "path": "a.jpg", "reason": "offen",
        "retry": "2026-12-19T00:00:00+00:00",
        "since": "2026-12-02T00:00:00+00:00",
        "size": 40, "attempts": 1,
    }


def test_dashboard_report_struktur_und_companion_filter(env):
    _write_log(env, [
        _storage_line(NOW - timedelta(minutes=10), 1 * GIB, 64 * GIB),
        _local_line(NOW - timedelta(minutes=9),
                    "[LEBENSZEICHEN] WorkManager: Überwachung läuft."),
        _local_line(NOW - timedelta(minutes=8), "[PHASE] Sicherung läuft."),
        _local_line(NOW - timedelta(minutes=7),
                    "[LEBENSZEICHEN] WorkManager: Überwachung läuft. "
                    "aber Bedienungshilfe fehlt"),
        _local_line(NOW - timedelta(minutes=6),
                    "[FEHLER] Google Fotos ist nicht installiert."),
    ])
    report = dashboard_report({"ControlRoot": str(env.control)}, now=NOW)
    assert set(report) == {"days", "days_count", "storage", "issues",
                           "companion", "companion_link"}
    link = report["companion_link"]
    assert link["online"] is False and link["last_heartbeat"] is None
    assert link["commands"] == []
    assert "diagnose" in link["allowed_commands"]
    assert report["storage"]["free_bytes"] == 1 * GIB
    assert report["issues"] == []
    assert len(report["days"]) == 30 and sum(report["days_count"].values()) == 0

    recent = report["companion"]["recent"]
    assert len(recent) == 4
    assert not any(line.endswith("Überwachung läuft.") for line in recent)
    assert any("aber Bedienungshilfe fehlt" in line for line in recent)
    assert any("[PHASE] Sicherung läuft." in line for line in recent)
    assert any("[SPEICHER" in line for line in recent)

    important = report["companion"]["important"]
    assert len(important) == 2
    assert any("[PHASE]" in line for line in important)
    assert any("[FEHLER]" in line for line in important)
    assert not any("[LEBENSZEICHEN]" in line for line in important)


def test_kaputte_csv_dateien_erzeugen_keinen_abbruch(env):
    completed_path().write_bytes(b"\xff\xfe\x00invalid-utf8")
    blocked_path().write_bytes(b"\xff\xfe\x00invalid-utf8")
    unverified_path().write_bytes(b"\xff\xfe\x00invalid-utf8")
    bytes_by_day, count_by_day = daily_verified_uploads(days=7, now=NOW)
    assert len(bytes_by_day) == 7 and sum(bytes_by_day.values()) == 0
    assert sum(count_by_day.values()) == 0
    assert problem_files() == []
