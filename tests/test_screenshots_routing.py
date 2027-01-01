"""Screenshots gehen optional in einen eigenen Zielordner (z. B. OneDrive)."""
import errno
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import log_path, media, pipeline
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


def test_screenshots_fall_back_when_target_not_writable(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "_exiftool_date", lambda _path: None)
    target = tmp_path / "onedrive-screenshots"
    target.mkdir()
    cfg = _cfg(tmp_path, monkeypatch, str(target))
    inbox = Path(cfg["InboxRoot"])
    archive = Path(cfg["SourceRoot"])
    shot = inbox / "Screenshot_2026-12-15-303030.png"
    shot.write_bytes(b"s" * 32)
    _old_mtime(shot)
    photo = inbox / "IMG_20261215_120000.jpg"
    photo.write_bytes(b"p" * 32)
    _old_mtime(photo)

    real_access = os.access
    monkeypatch.setattr(
        os, "access",
        lambda path, mode: False if Path(path) == target else real_access(path, mode),
    )

    pipeline.run_import(cfg)

    assert (inbox / "Screenshots" / shot.name).exists()
    assert not (target / shot.name).exists()
    assert (archive / "2026.12" / photo.name).exists()
    log_text = log_path().read_text(encoding="utf-8")
    assert "nicht beschreibbar" in log_text


@pytest.mark.parametrize("err", [
    OSError(errno.EIO, "Input/output error"),
    PermissionError(errno.EACCES, "Permission denied"),
])
def test_screenshots_fall_back_on_move_oserror(tmp_path, monkeypatch, err):
    monkeypatch.setattr(media, "_exiftool_date", lambda _path: None)
    target = tmp_path / "onedrive-screenshots"
    target.mkdir()
    cfg = _cfg(tmp_path, monkeypatch, str(target))
    inbox = Path(cfg["InboxRoot"])
    archive = Path(cfg["SourceRoot"])
    shot1 = inbox / "Screenshot_2026-12-15-010101.png"
    shot2 = inbox / "Screenshot_2026-12-15-020202.png"
    photo = inbox / "IMG_20261215_130000.jpg"
    for item, payload in ((shot1, b"1" * 32), (shot2, b"2" * 32), (photo, b"p" * 32)):
        item.write_bytes(payload)
        _old_mtime(item)

    real_rename = Path.rename
    real_copy2 = shutil.copy2
    attempts: list[Path] = []

    def fail_rename(self, dst):
        if Path(dst).parent == target:
            attempts.append(Path(dst))
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_rename(self, dst)

    def fail_copy2(src, dst, *args, **kwargs):
        dst_path = Path(dst)
        if dst_path.parent == target:
            dst_path.write_bytes(b"partial")
            raise err
        return real_copy2(src, dst, *args, **kwargs)

    monkeypatch.setattr(Path, "rename", fail_rename)
    monkeypatch.setattr(shutil, "copy2", fail_copy2)

    pipeline.run_import(cfg)

    assert len(attempts) == 1
    assert (inbox / "Screenshots" / shot1.name).read_bytes() == b"1" * 32
    assert (inbox / "Screenshots" / shot2.name).read_bytes() == b"2" * 32
    assert not (target / shot1.name).exists()
    assert not (target / shot2.name).exists()
    assert (archive / "2026.12" / photo.name).read_bytes() == b"p" * 32
    assert "nicht beschreibbar" in log_path().read_text(encoding="utf-8")
