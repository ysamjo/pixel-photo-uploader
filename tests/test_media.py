"""Tests fuer EXIF-Sub-IFD-, exiftool- und Fallback-Datumsbestimmung in app.media."""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from app import media


def _save_jpeg_with_exif(
    path: Path,
    *,
    datetime_original: str | None = None,
    datetime_digitized: str | None = None,
    ifd0_datetime: str | None = None,
) -> None:
    img = Image.new("RGB", (8, 8), color=(10, 20, 30))
    exif = Image.Exif()
    if ifd0_datetime is not None:
        exif[0x0132] = ifd0_datetime  # IFD0 DateTime (oft Bearbeitungsdatum)
    exif_ifd = exif.get_ifd(0x8769)
    if datetime_original is not None:
        exif_ifd[0x9003] = datetime_original  # Exif Sub-IFD DateTimeOriginal
    if datetime_digitized is not None:
        exif_ifd[0x9004] = datetime_digitized  # Exif Sub-IFD DateTimeDigitized
    img.save(path, format="JPEG", exif=exif.tobytes())


def test_media_date_reads_exif_sub_ifd_original_over_filename_and_mtime(tmp_path):
    p = tmp_path / "2026-08-25 12.00.00.jpg"
    _save_jpeg_with_exif(p, datetime_original="2026:07:14 09:30:15")
    aug_ts = datetime(2026, 8, 25, 12, 0, 0).timestamp()
    os.utime(p, (aug_ts, aug_ts))

    assert media.media_date(p) == datetime(2026, 7, 14, 9, 30, 15)


def test_media_date_reads_exif_sub_ifd_digitized_when_original_missing(tmp_path):
    p = tmp_path / "IMG_no_date.jpg"
    _save_jpeg_with_exif(p, datetime_digitized="2025:11:03 18:05:44")

    assert media.media_date(p) == datetime(2025, 11, 3, 18, 5, 44)


def test_media_date_ignores_ifd0_datetime_and_uses_filename(tmp_path, monkeypatch):
    p = tmp_path / "2026-06-12 10.00.00.jpg"
    _save_jpeg_with_exif(p, ifd0_datetime="2026:08:25 12:00:00")
    monkeypatch.setattr(media, "_exiftool_date", lambda _path: None)

    assert media.media_date(p) == datetime(2026, 6, 12, 0, 0, 0)


def test_parse_exif_datetime_rejects_zero_and_invalid_years():
    assert media._parse_exif_datetime("0000:00:00 00:00:00") is None
    assert media._parse_exif_datetime("1904:01:01 00:00:00") is None
    assert media._parse_exif_datetime("1970:01:01 00:00:00") is None
    assert media._parse_exif_datetime("2100:01:01 00:00:00") is None
    assert media._parse_exif_datetime("2026:06:01 09:15:27abc") is None
    assert media._parse_exif_datetime("not-a-date") is None
    assert media._parse_exif_datetime("1985:03:10 12:00:00") == datetime(1985, 3, 10, 12, 0, 0)
    assert media._parse_exif_datetime(b"2024:05:01 12:00:00\x00") == datetime(2024, 5, 1, 12, 0, 0)
    assert media._parse_exif_datetime("2026:06:01 09:15:27\x00") == datetime(2026, 6, 1, 9, 15, 27)
    assert media._parse_exif_datetime("2025:07:18 13:03:33+02:00") == datetime(2025, 7, 18, 13, 3, 33)


def test_parse_exif_datetime_converts_z_to_local_time():
    expected = datetime(2026, 8, 31, 23, 30, 0, tzinfo=media.timezone.utc).astimezone().replace(tzinfo=None)
    assert media._parse_exif_datetime("2026:08:31 23:30:00Z") == expected


def test_media_date_falls_back_from_zero_original_to_digitized(tmp_path):
    p = tmp_path / "IMG_fallback.jpg"
    _save_jpeg_with_exif(
        p,
        datetime_original="0000:00:00 00:00:00",
        datetime_digitized="2025:09:12 08:15:00",
    )
    assert media.media_date(p) == datetime(2025, 9, 12, 8, 15, 0)


def test_media_date_uses_exiftool_for_video_and_skips_zero_tags(tmp_path, monkeypatch):
    p = tmp_path / "IMG_20260825_120000.mp4"
    p.write_bytes(b"fake-mp4")
    called = {}

    monkeypatch.setattr(media.shutil, "which", lambda name: "/usr/bin/exiftool" if name == "exiftool" else None)

    def fake_run(cmd, **_kwargs):
        called["cmd"] = cmd
        payload = [
            {
                "MediaCreateDate": "0000:00:00 00:00:00",
                "CreateDate": "2026:06:01 05:30:28",
            }
        ]
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload))

    monkeypatch.setattr(media.subprocess, "run", fake_run)

    assert media.media_date(p) == datetime(2026, 6, 1, 5, 30, 28)
    assert "-fast2" in called["cmd"]
    assert "QuickTimeUTC=1" in called["cmd"]
    assert "-d" not in called["cmd"]
    assert "--" in called["cmd"]


def test_exiftool_date_respects_tag_priority(tmp_path, monkeypatch):
    p = tmp_path / "clip.mov"
    p.write_bytes(b"fake-mov")
    monkeypatch.setattr(media.shutil, "which", lambda _name: "/usr/bin/exiftool")

    payload = [
        {
            "CreateDate": "2022:08:24 05:19:21",
            "MediaCreateDate": "2022:06:28 15:30:41",
            "CreationDate": "2022:06:27 10:00:00+02:00",
        }
    ]
    monkeypatch.setattr(
        media.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout=json.dumps(payload)),
    )

    assert media._exiftool_date(p) == datetime(2022, 6, 27, 10, 0, 0)


def test_exiftool_date_handles_bad_outputs_and_errors(tmp_path, monkeypatch):
    p = tmp_path / "photo.heic"
    p.write_bytes(b"fake-heic")

    monkeypatch.setattr(media.shutil, "which", lambda _name: None)
    assert media._exiftool_date(p) is None

    monkeypatch.setattr(media.shutil, "which", lambda _name: "/usr/bin/exiftool")

    for res in (
        SimpleNamespace(returncode=1, stdout='[{"CreateDate":"2026:01:01 12:00:00"}]'),
        SimpleNamespace(returncode=0, stdout="   "),
        SimpleNamespace(returncode=0, stdout="{invalid"),
        SimpleNamespace(returncode=0, stdout="{}"),
        SimpleNamespace(returncode=0, stdout="[]"),
        SimpleNamespace(returncode=0, stdout='[{"Error":"File format error"}]'),
    ):
        monkeypatch.setattr(media.subprocess, "run", lambda *_a, _r=res, **_kw: _r)
        assert media._exiftool_date(p) is None

    for exc in (
        subprocess.TimeoutExpired(cmd="exiftool", timeout=10),
        OSError("exec failed"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad byte"),
    ):
        def boom(*_a, _exc=exc, **_kw):
            raise _exc

        monkeypatch.setattr(media.subprocess, "run", boom)
        assert media._exiftool_date(p) is None


def test_media_date_does_not_call_exiftool_for_unknown_suffix(tmp_path, monkeypatch):
    p = tmp_path / "notes_20260405.txt"
    p.write_text("hi", encoding="utf-8")

    def fail_run(*_a, **_kw):
        raise AssertionError("exiftool darf fuer .txt nicht aufgerufen werden")

    monkeypatch.setattr(media.subprocess, "run", fail_run)
    assert media.media_date(p) == datetime(2026, 4, 5, 0, 0, 0)


def test_extension_sets_cover_jpe_and_webm():
    assert ".jpe" in media.PILLOW_EXIF_EXTS
    assert ".webm" in media.EXIFTOOL_EXTS
    assert ".3g2" in media.EXIFTOOL_EXTS
