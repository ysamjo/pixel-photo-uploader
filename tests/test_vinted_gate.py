"""Vinted-Gate im PPU: Vertrag, Fail-open und Ablage der Bilder."""
import io
import json
import os
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import pipeline, vinted_gate
from app.config import DEFAULTS, save_config_atomic


class _FakeResp:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def read(self, *_a):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _http_error(code: int, payload: dict) -> urllib.error.HTTPError:
    body = json.dumps(payload).encode("utf-8")
    return urllib.error.HTTPError(
        "http://gate/gate", code, "err", {}, io.BytesIO(body))


def test_gate_contract_multipart_file_field(monkeypatch, tmp_path):
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["timeout"] = timeout
        seen["headers"] = dict(req.header_items())
        seen["body"] = req.data
        return _FakeResp(200, json.dumps({
            "decision": "vinted", "kind": "front", "confidence": 0.93,
            "reason": "ok", "item": {"category": "hose"}, "cached": False,
            "file": "bild.jpg",
        }).encode("utf-8"))

    monkeypatch.setattr(vinted_gate.urllib.request, "urlopen", fake_urlopen)
    img = tmp_path / "bild.jpg"
    img.write_bytes(b"jpeg-bytes")
    result = vinted_gate.check_image("http://192.168.178.162:8090/", img, token="geheim")
    assert result["action"] == "vinted"
    assert result["gate"]["kind"] == "front"
    assert seen["url"] == "http://192.168.178.162:8090/gate"
    assert seen["timeout"] == 8.0
    assert seen["headers"].get("X-vk-token") == "geheim"
    assert b'name="file"; filename="bild.jpg"' in seen["body"]
    assert b"jpeg-bytes" in seen["body"]


def test_quota_503_with_defer_goes_to_queue(monkeypatch, tmp_path):
    def fake_urlopen(req, timeout=None):
        raise _http_error(503, {"detail": "quota", "action": "defer",
                                "defer_dir": "_warteschlange", "retry_after_seconds": 3600})

    monkeypatch.setattr(vinted_gate.urllib.request, "urlopen", fake_urlopen)
    img = tmp_path / "a.jpg"
    img.write_bytes(b"x")
    result = vinted_gate.check_image("http://gate", img)
    assert result["action"] == "defer"
    assert result["defer_dir"] == "_warteschlange"


def test_unsafe_defer_dir_falls_back(monkeypatch, tmp_path):
    def fake_urlopen(req, timeout=None):
        raise _http_error(503, {"detail": "quota", "action": "defer",
                                "defer_dir": "../../etc"})

    monkeypatch.setattr(vinted_gate.urllib.request, "urlopen", fake_urlopen)
    img = tmp_path / "a.jpg"
    img.write_bytes(b"x")
    assert vinted_gate.check_image("http://gate", img)["defer_dir"] == "_warteschlange"


def test_offline_or_timeout_fails_open_to_archive(monkeypatch, tmp_path):
    def boom(req, timeout=None):
        raise TimeoutError("zu langsam")

    monkeypatch.setattr(vinted_gate.urllib.request, "urlopen", boom)
    img = tmp_path / "a.jpg"
    img.write_bytes(b"x")
    result = vinted_gate.check_image("http://gate", img)
    assert result["action"] == "archive" and result["failed"] is True


def test_other_http_errors_fail_open_to_archive(monkeypatch, tmp_path):
    def fake_urlopen(req, timeout=None):
        raise _http_error(503, {"detail": "anderes"})

    monkeypatch.setattr(vinted_gate.urllib.request, "urlopen", fake_urlopen)
    img = tmp_path / "a.jpg"
    img.write_bytes(b"x")
    result = vinted_gate.check_image("http://gate", img)
    assert result["action"] == "archive" and result["failed"] is True


def test_unreadable_json_fails_open(monkeypatch, tmp_path):
    monkeypatch.setattr(vinted_gate.urllib.request, "urlopen",
                        lambda req, timeout=None: _FakeResp(200, b"kein json"))
    img = tmp_path / "a.jpg"
    img.write_bytes(b"x")
    result = vinted_gate.check_image("http://gate", img)
    assert result["action"] == "archive" and result["failed"] is True


def test_still_extension_filter():
    assert vinted_gate.is_vinted_still("foto.jpg")
    assert vinted_gate.is_vinted_still("foto.HEIC")
    assert not vinted_gate.is_vinted_still("clip.mp4")
    assert not vinted_gate.is_vinted_still("raw.dng")
    assert not vinted_gate.is_vinted_still("foto.mov")


def _old_mtime(path: Path) -> None:
    old = int((datetime.now(timezone.utc) - timedelta(days=1)).timestamp())
    os.utime(path, ns=(old * 10**9, old * 10**9))


def _cfg(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("PPU_STATE_DIR", str(state))
    for name in ("inbox", "archive"):
        (tmp_path / name).mkdir()
    cfg = dict(DEFAULTS)
    cfg.update({
        "ImportEnabled": True, "InboxRoot": str(tmp_path / "inbox"),
        "SourceRoot": str(tmp_path / "archive"), "StableMinutes": 0,
        "VintedGateUrl": "http://192.168.178.162:8090",
        "VintedRoot": str(tmp_path / "vinted"),
    })
    save_config_atomic(cfg)
    return cfg


def test_sort_routes_vinted_review_defer_and_archive(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch)
    inbox = Path(cfg["InboxRoot"])
    vinted_root = Path(cfg["VintedRoot"])
    names = {
        "front_2026-12-15.jpg": {"action": "vinted", "reason": "ok"},
        "back_2026-12-15.jpg": {"action": "review", "reason": "unsicher"},
        "queue_2026-12-15.jpg": {"action": "defer", "defer_dir": "_warteschlange", "reason": "quota"},
        "family_2026-12-15.jpg": {"action": "archive", "reason": "kein Foto"},
        "screenshot_2026-12-15.jpg": None,
        "clip_2026-12-15.mp4": None,
    }
    for name in names:
        p = inbox / name
        p.write_bytes(name.encode("utf-8") * 4)
        _old_mtime(p)

    asked: list[str] = []

    def fake_check(gate_url, path, token=""):
        asked.append(Path(path).name)
        return names[Path(path).name]

    monkeypatch.setattr(vinted_gate, "check_image", fake_check)
    result = pipeline.run_import(cfg)

    # Nur Standbilder mit Kategorie Archive gehen ans Gate.
    assert sorted(asked) == ["back_2026-12-15.jpg", "family_2026-12-15.jpg",
                             "front_2026-12-15.jpg", "queue_2026-12-15.jpg"]
    month = "2026.12"
    assert not (inbox / "front_2026-12-15.jpg").exists()
    assert (vinted_root / "_eingang" / month / "front_2026-12-15.jpg").exists()
    assert (vinted_root / "_eingang" / "_pruefung" / "back_2026-12-15.jpg").exists()
    assert (vinted_root / "_warteschlange" / month / "queue_2026-12-15.jpg").exists()
    assert (Path(cfg["SourceRoot"]) / month / "family_2026-12-15.jpg").exists()
    assert (inbox / "Screenshots" / "screenshot_2026-12-15.jpg").exists()
    assert (Path(cfg["SourceRoot"]) / month / "clip_2026-12-15.mp4").exists()
    assert result["moved"] == 6
    # Nichts landet doppelt im Archiv, was nach Vinted ging.
    archived = sorted(p.name for p in (Path(cfg["SourceRoot"]) / month).iterdir())
    assert archived == ["clip_2026-12-15.mp4", "family_2026-12-15.jpg"]
    # Keine .part-Reste.
    assert not list(vinted_root.rglob("*.part"))


def test_gate_offline_falls_back_to_archive(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch)
    inbox = Path(cfg["InboxRoot"])
    pic = inbox / "familie_2026-12-15.jpg"
    pic.write_bytes(b"data" * 8)
    _old_mtime(pic)

    def boom(req, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(vinted_gate.urllib.request, "urlopen", boom)
    result = pipeline.run_import(cfg)
    month = "2026.12"
    assert (Path(cfg["SourceRoot"]) / month / "familie_2026-12-15.jpg").exists()
    assert not Path(cfg["VintedRoot"]).exists()
    assert result["moved"] == 1


def test_vinted_move_is_atomic_across_filesystems(tmp_path, monkeypatch):
    src = tmp_path / "inbox.jpg"
    src.write_bytes(b"abc" * 20)
    dest_dir = tmp_path / "ziel"
    real_replace = os.replace

    def rename_only(src_path, dst_path):
        # Quelle liegt auf einem anderen Dateisystem, Kopie-Rename klappt.
        if Path(src_path).parent != dest_dir:
            raise OSError(18, "Invalid cross-device link")
        return real_replace(src_path, dst_path)

    monkeypatch.setattr(pipeline.os, "replace", rename_only)
    result, dest = pipeline.move_vinted_file(src, dest_dir, "Test")
    assert result == "Moved" and dest == dest_dir / "inbox.jpg"
    assert dest.read_bytes() == b"abc" * 20
    assert not src.exists()
    assert not list(dest_dir.glob("*.part")) and not list(dest_dir.glob(".*.part"))
