"""Screenshots gehen optional in einen eigenen Zielordner (z. B. OneDrive)."""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import pipeline
from app.config import DEFAULTS, save_config_atomic


def _old_mtime(path: Path) -> None:
    old = int((datetime.now(timezone.utc) - timedelta(days=1)).timestamp())
    os.utime(path, ns=(old * 10**9, old * 10**9))


def _cfg(tmp_path, monkeypatch, screenshots_root: str):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("PPU_STATE_DIR", str(state))
    for name in ("inbox", "archive"):
        (tmp_path / name).mkdir()
    cfg = dict(DEFAULTS)
    cfg.update({
        "ImportEnabled": True, "InboxRoot": str(tmp_path / "inbox"),
        "SourceRoot": str(tmp_path / "archive"), "StableMinutes": 0,
        "ScreenshotsRoot": screenshots_root,
    })
    save_config_atomic(cfg)
    return cfg


def test_screenshots_go_to_configured_root(tmp_path, monkeypatch):
    target = tmp_path / "onedrive-screenshots"  # existiert absichtlich noch nicht
    cfg = _cfg(tmp_path, monkeypatch, str(target))
    inbox = Path(cfg["InboxRoot"])
    shot = inbox / "Screenshot_2026-12-15-101010.png"
    shot.write_bytes(b"s" * 32)
    _old_mtime(shot)
    mem = inbox / "meme_2026-12-15.gif"
    mem.write_bytes(b"m" * 32)
    _old_mtime(mem)

    pipeline.run_import(cfg)

    assert (target / shot.name).exists()
    assert not (inbox / "Screenshots" / shot.name).exists()
    # Memes bleiben unveraendert in der Inbox.
    assert (inbox / "Memes" / mem.name).exists()


def test_screenshots_fall_back_to_inbox_when_target_missing(tmp_path, monkeypatch):
    # Zielpfad ist durch eine Datei blockiert -> Ordner nicht anlegbar.
    blocker = tmp_path / "blocked"
    blocker.write_text("kein Ordner", encoding="utf-8")
    cfg = _cfg(tmp_path, monkeypatch, str(blocker / "screenshots"))
    inbox = Path(cfg["InboxRoot"])
    shot = inbox / "Screenshot_2026-12-15-202020.png"
    shot.write_bytes(b"s" * 32)
    _old_mtime(shot)

    pipeline.run_import(cfg)

    assert (inbox / "Screenshots" / shot.name).exists()


def test_screenshots_root_default_is_empty():
    assert DEFAULTS["ScreenshotsRoot"] == ""
