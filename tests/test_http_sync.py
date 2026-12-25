"""Tests for Phase 1 HTTP-Sync (TransportMode='HTTP', zero-copy staging, streaming, receipts, APK)."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import APP_VERSION, runner, state_root
from app.alerts import evaluate_and_notify
from app.batches import (
    confirm_staged,
    list_http_batches,
    repair_batches,
    resolve_staged_file,
    select_and_stage_batch,
    settle_refused,
)
from app.config import DEFAULTS, load_config, save_config_atomic
from app.setup import apply_setup
from app.store import (
    load_catalog,
    load_completion_sets,
    load_staged,
    load_unverified,
    save_catalog,
    save_staged,
)
from app.sync import preflight


@pytest.fixture
def http_env(tmp_path, monkeypatch):
    state = tmp_path / "state"
    archive = tmp_path / "archive"
    control = tmp_path / "control"
    staging = tmp_path / "staging"
    for d in (state, archive, control):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PPU_STATE_DIR", str(state))
    cfg = dict(DEFAULTS)
    cfg.update({
        "TransportMode": "HTTP",
        "CompanionToken": "",
        "SourceRoot": str(archive),
        "StagingRoot": "",
        "ControlRoot": str(control),
        "StableMinutes": 0,
    })
    save_config_atomic(cfg)
    return {
        "tmp": tmp_path,
        "state": state,
        "archive": archive,
        "control": control,
        "staging": staging,
        "cfg": cfg,
    }


@pytest.fixture
def client(http_env):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from app.server import create_app
    return TestClient(create_app())


def _seed_file(archive: Path, rel: str, data: bytes, fp: str = "fp1234567890abcdef") -> dict:
    p = archive / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    return {
        "Fingerprint": fp,
        "Sha256": sha,
        "RelativePath": rel,
        "Size": str(len(data)),
        "Stable": "True",
        "LastWriteUtc": datetime.now(timezone.utc).isoformat(),
    }


# --------------------------------------------------------------------------
# Config & Setup
# --------------------------------------------------------------------------
def test_config_allows_http_without_staging_root_and_rejects_unknown(http_env):
    loaded = load_config()
    assert loaded["TransportMode"] == "HTTP"
    assert loaded["StagingRoot"] == ""
    assert loaded["CompanionToken"] == ""

    bad = dict(http_env["cfg"], TransportMode="FTP")
    save_config_atomic(bad)
    with pytest.raises(ValueError, match="TransportMode"):
        load_config()

    # App mode still requires StagingRoot
    app_no_staging = dict(http_env["cfg"], TransportMode="App", StagingRoot="")
    save_config_atomic(app_no_staging)
    with pytest.raises(ValueError, match="StagingRoot"):
        load_config()

    # HTTP mode still allows StagingRoot to be populated (easy rollback)
    http_with_staging = dict(http_env["cfg"], TransportMode="HTTP",
                             StagingRoot=str(http_env["staging"]))
    save_config_atomic(http_with_staging)
    assert load_config()["StagingRoot"] == str(http_env["staging"])


def test_setup_http_mode_and_companion_token_preservation(http_env, client):
    form = {
        "TransportMode": "HTTP",
        "CompanionToken": "  s3cr3t-tok  ",
        "SourceRoot": str(http_env["archive"]),
        "StagingRoot": "",
        "ControlRoot": str(http_env["control"]),
        "BatchGiB": "5",
        "StableSeconds": "60",
    }
    res = apply_setup(form)
    assert res["ok"], res["errors"]
    cfg = load_config()
    assert cfg["TransportMode"] == "HTTP"
    assert cfg["CompanionToken"] == "s3cr3t-tok"
    assert cfg["StagingRoot"] == ""

    status = client.get("/api/status").json()
    assert status["transport_mode"] == "HTTP"
    assert status["setup"]["TransportMode"] == "HTTP"
    assert status["setup"]["CompanionToken"] == ""
    assert status["setup"]["CompanionTokenSet"] is True
    assert "s3cr3t-tok" not in client.get("/").text

    # Empty token preserves existing token
    form["CompanionToken"] = ""
    assert apply_setup(form)["ok"]
    assert load_config()["CompanionToken"] == "s3cr3t-tok"

    # Explicit clear removes token
    form["ClearCompanionToken"] = "1"
    assert apply_setup(form)["ok"]
    assert load_config()["CompanionToken"] == ""

    # Line break rejected
    form.pop("ClearCompanionToken")
    form["CompanionToken"] = "bad\ntoken"
    bad = apply_setup(form)
    assert not bad["ok"]
    assert any("CompanionToken" in e for e in bad["errors"])


# --------------------------------------------------------------------------
# Zero-Copy Staging, Repair, Preflight, Settlement
# --------------------------------------------------------------------------
def test_zero_copy_staging_and_preflight_skip_staging_root(http_env):
    cfg = dict(http_env["cfg"], StagingRoot=str(http_env["staging"]))
    save_config_atomic(cfg)
    entry = _seed_file(http_env["archive"], "2026.12/photo.jpg", b"0123456789abcdef" * 4)
    save_catalog([entry])

    pf = preflight(cfg)
    assert pf == {"batches": 0, "receipts": 0}
    assert not http_env["staging"].exists()

    count = select_and_stage_batch(cfg)
    assert count == 1
    assert not http_env["staging"].exists()  # Never created or copied into

    staged = load_staged()
    assert len(staged) == 1
    assert staged[0]["State"] == "Staged"
    assert staged[0]["StagedUtc"]
    assert staged[0]["BatchId"]
    assert staged[0]["PixelSuffix"] == f"/Batches/{staged[0]['BatchId']}/{staged[0]['StagedName']}"

    batches = list_http_batches(cfg)
    assert len(batches) == 1
    assert batches[0]["file_count"] == 1
    assert batches[0]["bytes"] == len(b"0123456789abcdef" * 4)
    assert batches[0]["files"][0]["sha256"] == entry["Sha256"]


def test_repair_batches_http_releases_missing_immediately(http_env):
    cfg = http_env["cfg"]
    e1 = _seed_file(http_env["archive"], "2026.12/keep.jpg", b"keep-bytes", fp="fp_keep_00001")
    e2 = _seed_file(http_env["archive"], "2026.12/gone.jpg", b"gone-bytes", fp="fp_gone_00002")
    save_catalog([e1, e2])
    assert select_and_stage_batch(cfg) == 2

    # Remove e2 from archive; repair_batches in HTTP mode must release immediately without waiting grace
    (http_env["archive"] / "2026.12/gone.jpg").unlink()
    repair_batches(cfg)

    staged = load_staged()
    assert [s["Fingerprint"] for s in staged] == ["fp_keep_00001"]
    unverified = load_unverified()
    assert [u["Fingerprint"] for u in unverified] == ["fp_gone_00002"]
    assert not http_env["staging"].exists()


def test_confirm_and_refuse_never_delete_source_in_http_mode(http_env):
    cfg = http_env["cfg"]
    e1 = _seed_file(http_env["archive"], "2026.12/done.jpg", b"done-data", fp="fp_done_00001")
    e2 = _seed_file(http_env["archive"], "2026.12/refused.jpg", b"refused-data", fp="fp_refu_00002")
    save_catalog([e1, e2])
    assert select_and_stage_batch(cfg) == 2
    staged = {s["Fingerprint"]: s for s in load_staged()}

    receipt_file = http_env["control"] / "receipt-test01.json"
    receipt_file.write_text(json.dumps({
        "version": 1,
        "receiptId": "test01",
        "removedPaths": [staged["fp_done_00001"]["PixelSuffix"]],
        "refusedPaths": [staged["fp_refu_00002"]["PixelSuffix"]],
    }), encoding="utf-8")

    assert confirm_staged(cfg) == 1
    assert settle_refused(cfg) == 1

    # Originals in SourceRoot must NEVER be deleted or modified
    assert (http_env["archive"] / "2026.12/done.jpg").read_bytes() == b"done-data"
    assert (http_env["archive"] / "2026.12/refused.jpg").read_bytes() == b"refused-data"
    assert load_staged() == []
    fps, _ = load_completion_sets()
    assert "fp_done_00001" in fps
    assert [u["Fingerprint"] for u in load_unverified()] == ["fp_refu_00002"]


# --------------------------------------------------------------------------
# HTTP Endpoints: Batches, Streaming, Range, Traversal, Token Auth
# --------------------------------------------------------------------------
def test_batches_endpoint_empty_active_and_ignores_copying(http_env, client):
    empty = client.get("/api/companion/batches")
    assert empty.status_code == 200
    assert empty.json() == {
        "ok": True,
        "transport_mode": "HTTP",
        "server_version": APP_VERSION,
        "batches": [],
    }

    entry = _seed_file(http_env["archive"], "2026.12/a.jpg", b"hello-world", fp="fp_aaa_111111")
    save_catalog([entry])
    select_and_stage_batch(http_env["cfg"])

    # Add a Copying entry which must be ignored
    staged = load_staged()
    staged.append({
        "Fingerprint": "fp_copy_999999",
        "Sha256": "deadbeef",
        "RelativePath": "2026.12/copying.jpg",
        "Size": "42",
        "BatchId": "20990101-000000",
        "StagedName": "000001-fp_copy_9999.jpg",
        "PixelSuffix": "/Batches/20990101-000000/000001-fp_copy_9999.jpg",
        "State": "Copying",
        "StagedUtc": "",
    })
    save_staged(staged)

    resp = client.get("/api/companion/batches")
    assert resp.status_code == 200
    batches = resp.json()["batches"]
    assert len(batches) == 1
    assert batches[0]["file_count"] == 1
    assert batches[0]["files"][0]["sha256"] == entry["Sha256"]


def test_file_download_range_and_traversal_protection(http_env, client):
    data = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    entry = _seed_file(http_env["archive"], "2026.12/video.bin", data, fp="fp_vid_123456")
    save_catalog([entry])
    select_and_stage_batch(http_env["cfg"])
    s = load_staged()[0]
    url = f"/api/companion/batches/{s['BatchId']}/files/{s['StagedName']}"

    # Full download
    full = client.get(url)
    assert full.status_code == 200
    assert full.content == data
    assert full.headers.get("x-file-sha256") == entry["Sha256"]
    assert full.headers.get("accept-ranges") == "bytes"

    # Partial content (Range)
    partial = client.get(url, headers={"Range": "bytes=0-9"})
    assert partial.status_code == 206
    assert partial.content == b"0123456789"
    assert partial.headers.get("content-range") == f"bytes 0-9/{len(data)}"
    assert partial.headers.get("x-file-sha256") == entry["Sha256"]

    # Invalid range
    invalid = client.get(url, headers={"Range": "bytes=999-1000"})
    assert invalid.status_code == 416

    # Missing file
    assert client.get(f"/api/companion/batches/{s['BatchId']}/files/missing.jpg").status_code == 404

    # Path traversal attempts
    secret = http_env["tmp"] / "secret.txt"
    secret.write_text("TOP SECRET", encoding="utf-8")
    assert client.get(f"/api/companion/batches/{s['BatchId']}/files/..%2fsecret.txt").status_code == 404
    assert client.get(f"/api/companion/batches/..%2fetc/files/passwd").status_code == 404
    assert resolve_staged_file(http_env["cfg"], s["BatchId"], "../secret.txt") is None

    # Symlink / relative escape in staged.json is also blocked
    bad_staged = list(load_staged())
    bad_staged.append({
        **s,
        "StagedName": "escape.txt",
        "RelativePath": "../secret.txt",
    })
    save_staged(bad_staged)
    assert client.get(f"/api/companion/batches/{s['BatchId']}/files/escape.txt").status_code == 404


def test_companion_token_auth_on_all_protected_endpoints(http_env, client):
    cfg = dict(http_env["cfg"], CompanionToken="my-secret-token")
    save_config_atomic(cfg)
    entry = _seed_file(http_env["archive"], "2026.12/a.jpg", b"abc", fp="fp_auth_12345")
    save_catalog([entry])
    select_and_stage_batch(cfg)
    s = load_staged()[0]
    file_url = f"/api/companion/batches/{s['BatchId']}/files/{s['StagedName']}"
    receipt_body = {
        "version": 1,
        "receiptId": "auth_0001",
        "removedPaths": [s["PixelSuffix"]],
        "refusedPaths": [],
    }

    # Without token -> 401
    assert client.post("/api/companion/heartbeat", json={"phase": "IDLE"}).status_code == 401
    assert client.get("/api/companion/batches").status_code == 401
    assert client.get(file_url).status_code == 401
    assert client.post("/api/companion/receipt", json=receipt_body).status_code == 401

    # Wrong token -> 401
    bad_hdr = {"X-PPU-Token": "wrong"}
    assert client.post("/api/companion/heartbeat", json={"phase": "IDLE"}, headers=bad_hdr).status_code == 401
    assert client.get("/api/companion/batches", headers=bad_hdr).status_code == 401
    assert client.get(file_url, headers=bad_hdr).status_code == 401
    assert client.post("/api/companion/receipt", json=receipt_body, headers=bad_hdr).status_code == 401

    # Correct token -> 200
    ok_hdr = {"X-PPU-Token": "my-secret-token"}
    assert client.post("/api/companion/heartbeat", json={"phase": "IDLE"}, headers=ok_hdr).status_code == 200
    assert client.get("/api/companion/batches", headers=ok_hdr).status_code == 200
    assert client.get(file_url, headers=ok_hdr).status_code == 200
    assert client.post("/api/companion/receipt", json=receipt_body, headers=ok_hdr).status_code == 200


# --------------------------------------------------------------------------
# Receipt Endpoint & End-to-End Settlement
# --------------------------------------------------------------------------
def test_receipt_endpoint_validation_idempotency_and_e2e_settlement(http_env, client):
    cfg = http_env["cfg"]
    e1 = _seed_file(http_env["archive"], "2026.12/one.jpg", b"one", fp="fp_one_11111")
    e2 = _seed_file(http_env["archive"], "2026.12/two.jpg", b"two", fp="fp_two_22222")
    save_catalog([e1, e2])
    select_and_stage_batch(cfg)
    by_fp = {s["Fingerprint"]: s for s in load_staged()}

    # Validation errors
    assert client.post("/api/companion/receipt", content=b"x=1",
                       headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 415
    big = json.dumps({"version": 1, "receiptId": "big1", "removedPaths": ["a" * 300000]})
    assert client.post("/api/companion/receipt", content=big,
                       headers={"Content-Type": "application/json"}).status_code == 413
    assert client.post("/api/companion/receipt", json={
        "version": 1, "receiptId": "../evil", "removedPaths": [], "refusedPaths": [],
    }).status_code == 400
    assert client.post("/api/companion/receipt", json={
        "version": 2, "receiptId": "valid1", "removedPaths": [], "refusedPaths": [],
    }).status_code == 400
    assert client.post("/api/companion/receipt", json={
        "version": 1, "receiptId": "valid1", "removedPaths": "not-a-list", "refusedPaths": [],
    }).status_code == 400
    assert client.post("/api/companion/receipt", json={
        "version": 1, "receiptId": "valid1", "removedPaths": [], "refusedPaths": [],
        "remainingCount": True,
    }).status_code == 400

    # Valid receipt
    payload = {
        "version": 1,
        "receiptId": "rcpt_2026_01",
        "removedPaths": [by_fp["fp_one_11111"]["PixelSuffix"]],
        "refusedPaths": [by_fp["fp_two_22222"]["PixelSuffix"]],
        "createdAtEpochMs": 1700000000000,
        "remainingCount": 0,
    }
    r1 = client.post("/api/companion/receipt", json=payload)
    assert r1.status_code == 200
    assert r1.json() == {"ok": True, "receipt_id": "rcpt_2026_01", "duplicate": False}
    assert (http_env["control"] / "receipt-rcpt_2026_01.json").is_file()
    assert not list(http_env["control"].glob(".receipt-*.tmp"))
    assert runner.pending_request() == "sync"

    # Duplicate receiptId
    r2 = client.post("/api/companion/receipt", json=payload)
    assert r2.status_code == 200
    assert r2.json() == {"ok": True, "receipt_id": "rcpt_2026_01", "duplicate": True}

    # End-to-end settlement
    assert confirm_staged(cfg) == 1
    assert settle_refused(cfg) == 1
    assert (http_env["archive"] / "2026.12/one.jpg").is_file()
    assert (http_env["archive"] / "2026.12/two.jpg").is_file()
    fps, _ = load_completion_sets()
    assert "fp_one_11111" in fps
    assert [u["Fingerprint"] for u in load_unverified()] == ["fp_two_22222"]


# --------------------------------------------------------------------------
# APK Endpoint & Alerts & pull_now command
# --------------------------------------------------------------------------
def test_apk_endpoint_picks_highest_semver_and_404_when_missing(http_env, client):
    # No APK present
    assert client.get("/api/companion/apk").status_code == 404

    apk_dir = state_root() / "apk"
    apk_dir.mkdir(parents=True, exist_ok=True)
    (apk_dir / "PixelPhotoCompanion-1.2.9.apk").write_bytes(b"old-9")
    (apk_dir / "PixelPhotoCompanion-1.10.0.apk").write_bytes(b"new-10")
    (http_env["control"] / "PixelPhotoCompanion-1.9.9.apk").write_bytes(b"mid-9")

    # No token required even if CompanionToken is set
    cfg = dict(http_env["cfg"], CompanionToken="secret-123")
    save_config_atomic(cfg)
    resp = client.get("/api/companion/apk")
    assert resp.status_code == 200
    assert resp.content == b"new-10"
    assert resp.headers.get("content-type") == "application/vnd.android.package-archive"
    assert "PixelPhotoCompanion-1.10.0.apk" in resp.headers.get("content-disposition", "")


def test_http_alerts_omit_resilio_text(http_env, monkeypatch):
    cfg = dict(http_env["cfg"], NotifyUrl="https://ntfy.sh/test", AlertStallHours=6)
    now = datetime.now(timezone.utc)
    wd = http_env["state"] / "photos-watchdog"
    wd.mkdir(exist_ok=True)
    (wd / "photos-watchdog-status.json").write_text(json.dumps({
        "state": "offline",
        "message": "ADB down",
        "observedAt": now.timestamp(),
    }), encoding="utf-8")

    # Seed old heartbeat for offline + low storage
    from app.companion_link import record_heartbeat
    record_heartbeat({
        "storage_free_bytes": 100 * 1024**2,
        "storage_total_bytes": 16 * 1024**3,
    }, now=now)

    sent: list[str] = []

    class FakeResp:
        status = 200
        def close(self):
            pass

    def fake_open(req, timeout=None):
        sent.append(req.data.decode("utf-8"))
        return FakeResp()

    # Low storage triggers immediately
    res_low = evaluate_and_notify(cfg, now=now, urlopen=fake_open)
    assert "pixel_storage_low" in res_low["sent"]
    assert "Resilio" not in sent[-1]

    # Offline after stall hours (fresh watchdog reporting ADB offline)
    later = now + timedelta(hours=7)
    (wd / "photos-watchdog-status.json").write_text(json.dumps({
        "state": "offline",
        "message": "ADB down",
        "observedAt": later.timestamp(),
    }), encoding="utf-8")
    res_off = evaluate_and_notify(cfg, now=later, urlopen=fake_open)
    assert "pixel_offline" in res_off["sent"]
    offline_msg = res_off["alerts"]["pixel_offline"]["message"]
    assert "Resilio" not in offline_msg
    assert "HTTP-Lebenszeichen" in offline_msg


def test_pull_now_command_allowed(client):
    resp = client.post("/api/companion/command", json={"action": "pull_now"})
    assert resp.status_code == 200
    assert resp.json()["command"]["action"] == "pull_now"


def test_http_batches_immediately_exclude_receipted_files_before_watcher_settles(http_env, client):
    cfg = http_env["cfg"]
    archive = Path(cfg["SourceRoot"])
    cat = [
        _seed_file(archive, "2026.12/a.jpg", b"alpha" * 50, fp="aaaa111122223333"),
        _seed_file(archive, "2026.12/b.jpg", b"bravo" * 60, fp="bbbb444455556666"),
    ]
    save_catalog(cat)
    assert select_and_stage_batch(cfg) == 2

    initial = client.get("/api/companion/batches").json()["batches"]
    assert len(initial) == 1
    files = initial[0]["files"]
    assert len(files) == 2

    # POST receipt for first file (removed) WITHOUT running watcher confirm_staged()
    r1 = client.post("/api/companion/receipt", json={
        "version": 1,
        "receiptId": "1798181200000-aa11bb22",
        "removedPaths": [f"/storage/emulated/0/DCIM/PixelHttp{files[0]['pixel_suffix']}"],
        "refusedPaths": [],
    })
    assert r1.status_code == 200

    after_one = client.get("/api/companion/batches").json()["batches"]
    assert len(after_one) == 1
    assert [f["staged_name"] for f in after_one[0]["files"]] == [files[1]["staged_name"]]

    # POST receipt for second file (refused) WITHOUT running watcher settle_refused()
    r2 = client.post("/api/companion/receipt", json={
        "version": 1,
        "receiptId": "1798181205000-cc33dd44",
        "removedPaths": [],
        "refusedPaths": [f"/storage/emulated/0/DCIM/PixelHttp{files[1]['pixel_suffix']}"],
    })
    assert r2.status_code == 200

    after_all = client.get("/api/companion/batches").json()["batches"]
    assert after_all == []
