"""Media helpers: stability check, date detection, category.

Windows uses System.Drawing + Shell.Application (COM). Both are unavailable
on Linux, so this uses Pillow (Exif Sub-IFD DateTimeOriginal/DateTimeDigitized)
plus optional exiftool for HEIC/RAW/video metadata, with filename/mtime fallback.
Behavior for Screenshots/Memes rules is kept identical.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

DATE_RE = re.compile(
    r"(?<!\d)(?P<year>20\d{2})[-._]?(?P<month>0[1-9]|1[0-2])[-._]?(?P<day>0[1-9]|[12]\d|3[01])(?!\d)"
)
SCREENSHOT_RE = re.compile(r"screenshot|screen[ _-]?shot|bildschirmfoto|bildschirmaufnahme", re.I)
MEME_RE = re.compile(r"meme|sticker|giphy|tenor|9gag", re.I)

PILLOW_EXIF_EXTS = {".jpg", ".jpeg", ".jpe", ".tif", ".tiff"}
EXIFTOOL_EXTS = PILLOW_EXIF_EXTS | {
    ".heic", ".heif", ".png", ".webp",
    ".dng", ".cr2", ".cr3", ".nef", ".nrw", ".arw", ".rw2", ".orf", ".raf", ".pef", ".srw",
    ".mp4", ".mov", ".m4v", ".3gp", ".3g2", ".mts", ".m2ts", ".avi", ".mkv", ".wmv", ".mpg", ".mpeg", ".webm",
}
_EXIF_IFD_TAG = 0x8769
_TAG_DATETIME_ORIGINAL = 0x9003
_TAG_DATETIME_DIGITIZED = 0x9004
_EXIF_DATETIME_RE = re.compile(
    r"^(?P<dt>\d{4}:\d{2}:\d{2} \d{2}:\d{2}:\d{2})"
    r"(?:\.\d+)?"
    r"(?P<tz>Z|[+-]\d{2}:?\d{2})?$"
)
_EXIFTOOL_DATE_TAGS = (
    "CreationDate",
    "DateTimeOriginal",
    "MediaCreateDate",
    "TrackCreateDate",
    "CreateDate",
)


def is_file_ready(path: Path, stable_before_utc: datetime) -> bool:
    """Stable = mtime older than threshold + readable. Linux has no Win32
    exclusive-open semantics; readability + mtime is the portable equivalent."""
    try:
        st = path.stat()
    except OSError:
        return False
    mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
    if mtime > stable_before_utc:
        return False
    try:
        with path.open("rb"):
            pass
    except OSError:
        return False
    return True


def _parse_exif_datetime(value: object) -> datetime | None:
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("ascii", errors="ignore")
    if not isinstance(value, str):
        return None
    cleaned = value.replace("\x00", "").strip()
    m = _EXIF_DATETIME_RE.match(cleaned)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group("dt"), "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    # Broken sentinel dates: 0000:.., QuickTime epoch 1904-01-01, Unix epoch 1970-01-01.
    if dt.year < 1905 or dt.year > 2099:
        return None
    if dt.year == 1970 and dt.month == 1 and dt.day == 1:
        return None
    # Keys:CreationDate mit explizitem Z (UTC) in lokale Zeitzone umrechnen,
    # damit Aufnahmen um den Monatswechsel (z. B. 23:30Z) im richtigen Monat landen.
    if m.group("tz") == "Z":
        return dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    return dt


def media_date(path: Path) -> datetime:
    suffix = path.suffix.lower()
    if suffix in PILLOW_EXIF_EXTS:
        dt = _exif_original(path)
        if dt is not None:
            return dt
    if suffix in EXIFTOOL_EXTS:
        dt = _exiftool_date(path)
        if dt is not None:
            return dt
    m = DATE_RE.search(path.name)
    if m:
        try:
            return datetime(int(m["year"]), int(m["month"]), int(m["day"]))
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return datetime.now()


def _exif_original(path: Path) -> datetime | None:
    try:
        from PIL import Image  # type: ignore
    except Exception:
        return None
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            if not exif:
                return None
            # Pillow >= 10 liefert in getexif() nur IFD0; DateTimeOriginal
            # (0x9003) und DateTimeDigitized (0x9004) liegen im Exif-Sub-IFD.
            exif_ifd = None
            try:
                exif_ifd = exif.get_ifd(_EXIF_IFD_TAG)
            except Exception:
                exif_ifd = None
            if exif_ifd:
                for tag_id in (_TAG_DATETIME_ORIGINAL, _TAG_DATETIME_DIGITIZED):
                    dt = _parse_exif_datetime(exif_ifd.get(tag_id))
                    if dt is not None:
                        return dt
            for tag_id in (_TAG_DATETIME_ORIGINAL, _TAG_DATETIME_DIGITIZED):
                dt = _parse_exif_datetime(exif.get(tag_id))
                if dt is not None:
                    return dt
    except Exception:
        return None
    return None


def _exiftool_date(path: Path) -> datetime | None:
    exiftool = shutil.which("exiftool")
    if not exiftool:
        return None
    # QuickTimeUTC=1 konvertiert Integer-UTC-Tags (CreateDate/MediaCreateDate/
    # TrackCreateDate) in die lokale Container-TZ (TZ=Europe/Berlin).
    # Keys:CreationDate enthaelt seinen Offset bereits (und wird nicht geaendert).
    # -fast2 ueberspringt bei MP4/MOV/HEIC das grosse mdat-Atom.
    cmd = [
        exiftool,
        "-fast2",
        "-j",
        "-q",
        "-q",
        "-api",
        "QuickTimeUTC=1",
        *(f"-{tag}" for tag in _EXIFTOOL_DATE_TAGS),
        "--",
        str(path),
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if res.returncode != 0 or not res.stdout.strip():
        return None
    try:
        rows = json.loads(res.stdout)
    except ValueError:
        return None
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        return None
    row = rows[0]
    for tag in _EXIFTOOL_DATE_TAGS:
        dt = _parse_exif_datetime(row.get(tag))
        if dt is not None:
            return dt
    return None


def image_dimensions(path: Path) -> tuple[int, int]:
    try:
        from PIL import Image  # type: ignore
    except Exception:
        return (0, 0)
    try:
        with Image.open(path) as img:
            return (int(img.width), int(img.height))
    except Exception:
        return (0, 0)


def media_category(path: Path) -> str:
    if SCREENSHOT_RE.search(path.name):
        return "Screenshots"
    ext = path.suffix.lower()
    width, height = (0, 0)
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    if ext in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"} and size <= 5 * 1024 * 1024:
        width, height = image_dimensions(path)
    if ext == ".png" and width > 0 and height > 0:
        portrait = height >= 1200 and (height / float(width)) >= 1.45
        landscape = width >= 1200 and (width / float(height)) >= 1.45
        if portrait or landscape:
            return "Screenshots"
    if MEME_RE.search(path.name):
        return "Memes"
    if ext in {".gif", ".webp"} and size <= 1024 * 1024:
        return "Memes"
    return "Archive"
