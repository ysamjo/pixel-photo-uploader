"""Import + sort pipeline (Dropbox -> Inbox -> Archive/YYYY.MM).

Mirrors Invoke-ImportPipeline + Move-MediaFile from the PS1, minus the
Windows-only exclusive-lock check (see media.is_file_ready).
"""
from __future__ import annotations

import errno
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .fingerprints import file_sha256, is_supported_media
from .media import is_file_ready, media_category, media_date
from .runner import touch_heartbeat
from .util import write_log
from .vinted_gate import MAX_UPLOAD_BYTES, classify_paths, is_vinted_still

# Cloud mounts (rclone/FUSE, e.g. via ZimaOS Files) and sync clients leave
# debris that must never enter the archive or a handover batch. The Dropbox
# sweep and the inbox sort both skip these; the archive walk keeps them out
# via is_supported_media, but a stale ".sync" copy of a photo carries a valid
# extension, so the directory check below is the load-bearing one.
SKIP_DIR_NAMES = frozenset({
    ".sync", "@eaDir", ".stfolder", ".stversions", ".Trash-1000", ".dropbox.cache",
})
SKIP_SUFFIXES = frozenset({".tmp", ".part", ".crdownload", ".!sync", ".download"})
SKIP_PREFIXES = ("~", ".~")
SKIP_FILENAMES = frozenset({"Thumbs.db", ".DS_Store", "desktop.ini"})


def is_ignorable(path: Path) -> bool:
    """True for sync debris, partial downloads and OS thumbnails."""
    name = path.name
    if name in SKIP_FILENAMES or name.startswith(SKIP_PREFIXES):
        return True
    if Path(name).suffix.lower() in SKIP_SUFFIXES:
        return True
    lowered = name.lower()
    if ".sync-conflict" in lowered or ".syncthing" in lowered:
        return True
    return any(part in SKIP_DIR_NAMES for part in path.parts)


def _unique_destination(folder: Path, name: str) -> Path:
    cand = folder / name
    if not cand.exists():
        return cand
    stem, suffix = Path(name).stem, Path(name).suffix
    i = 1
    while True:
        cand = folder / f"{stem} ({i}){suffix}"
        if not cand.exists():
            return cand
        i += 1


def _find_duplicate(source: Path, folder: Path,
                    index: "_DestinationIndex | None" = None) -> Path | None:
    size = source.stat().st_size
    if index is None:
        candidates = [f for f in folder.iterdir()
                      if f.is_file() and not f.is_symlink() and f.stat().st_size == size]
    else:
        candidates = index.candidates(folder, size)
    if not candidates:
        return None
    src_hash = file_sha256(source)
    for cand in candidates:
        if file_sha256(cand) == src_hash:
            return cand
    return None


def _relocate(source: Path, dest: Path) -> None:
    """Move within one filesystem, copy+delete across filesystems.

    Cloud mounts (ZimaOS Files links for Dropbox/OneDrive) live on a different
    filesystem than the local archive, so Path.rename raises EXDEV there.
    The copy is size-checked before the source is removed.
    """
    try:
        source.rename(dest)
        return
    except OSError as exc:
        if exc.errno not in (errno.EXDEV, None) and "Invalid cross-device" not in str(exc):
            raise
    try:
        shutil.copy2(source, dest)
        if dest.stat().st_size != source.stat().st_size:
            raise IOError(f"Size check failed moving {source} -> {dest}")
    except BaseException:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    source.unlink()


class _DestinationIndex:
    """One size listing per destination folder per import run.

    Without it, moving N files into the same folder lists and stats that
    folder N times (quadratic in bulk imports); with it, once, plus one
    append per moved file. Entries only ever grow during a run (moves land,
    nothing leaves a destination), so the index cannot go stale mid-run.
    """

    def __init__(self) -> None:
        self._by_folder: dict[str, dict[int, list[Path]]] = {}

    def candidates(self, folder: Path, size: int) -> list[Path]:
        by_size = self._by_folder.get(str(folder))
        if by_size is None:
            by_size = {}
            try:
                children = list(folder.iterdir())
            except OSError:
                children = []
            for child in children:
                try:
                    if child.is_file() and not child.is_symlink() and not child.name.startswith("."):
                        by_size.setdefault(child.stat().st_size, []).append(child)
                except OSError:
                    continue
            self._by_folder[str(folder)] = by_size
        return list(by_size.get(size, []))

    def note_moved(self, folder: Path, path: Path, size: int) -> None:
        self._by_folder.setdefault(str(folder), {}).setdefault(size, []).append(path)


def move_media_file(source: Path, folder: Path, reason: str,
                    index: "_DestinationIndex | None" = None) -> tuple[str, Path | None]:
    folder.mkdir(parents=True, exist_ok=True)
    dup = _find_duplicate(source, folder, index)
    if dup is not None:
        source.unlink()
        write_log(f"Duplicate removed ({reason}): {source}; identical to {dup}", "OK")
        return ("Duplicate", None)
    dest = _unique_destination(folder, source.name)
    size = source.stat().st_size
    _relocate(source, dest)
    if index is not None:
        index.note_moved(folder, dest, size)
    write_log(f"Moved ({reason}): {source} -> {dest}", "OK")
    return ("Moved", dest)


def _relocate_vinted(source: Path, dest: Path) -> None:
    """Atomarer Move nach Vinted: gleiche Platte per os.replace, sonst .part + Rename."""
    try:
        os.replace(source, dest)
        return
    except OSError as exc:
        if exc.errno not in (errno.EXDEV, None) and "Invalid cross-device" not in str(exc):
            raise
    part = dest.with_name(f".{dest.name}.part")
    try:
        shutil.copy2(source, part)
        if part.stat().st_size != source.stat().st_size:
            raise IOError(f"Size check failed moving {source} -> {dest}")
        os.replace(part, dest)
        source.unlink()
    except Exception:
        try:
            part.unlink()
        except OSError:
            pass
        raise


def move_vinted_file(source: Path, folder: Path, reason: str,
                     index: "_DestinationIndex | None" = None) -> tuple[str, Path | None]:
    folder.mkdir(parents=True, exist_ok=True)
    dup = _find_duplicate(source, folder, index)
    if dup is not None:
        source.unlink()
        write_log(f"Duplicate removed ({reason}): {source}; identical to {dup}", "OK")
        return ("Duplicate", None)
    dest = _unique_destination(folder, source.name)
    size = source.stat().st_size
    _relocate_vinted(source, dest)
    if index is not None:
        index.note_moved(folder, dest, size)
    write_log(f"Moved ({reason}): {source} -> {dest}", "OK")
    return ("Moved", dest)


CLOUD_SWEEP_TIMEOUT_SECONDS = 60.0
_CLOUD_WAIT_SLICE_SECONDS = 5.0
_ACTIVE_CLOUD_PROCS: dict[str, subprocess.Popen[bytes]] = {}
_CLOUD_LIST_SCRIPT = (
    "import os, stat, sys\n"
    "root = sys.argv[1]\n"
    "skip = set(sys.argv[2:])\n"
    "try:\n"
    "    st = os.stat(root)\n"
    "except FileNotFoundError:\n"
    "    sys.exit(2)\n"
    "except OSError as exc:\n"
    "    sys.stderr.write(f'{exc}\\n')\n"
    "    sys.exit(3)\n"
    "if not stat.S_ISDIR(st.st_mode):\n"
    "    sys.exit(2)\n"
    "for cur, dirs, files in os.walk(root):\n"
    "    dirs[:] = sorted(d for d in dirs if d not in skip)\n"
    "    for name in sorted(files):\n"
    "        sys.stdout.buffer.write(os.fsencode(os.path.join(cur, name)) + b'\\0')\n"
)


def _list_cloud_files(folder: Path, name: str, phase: str,
                      timeout: float | None = None) -> list[Path] | None:
    """List cloud files in a guarded subprocess so hung FUSE mounts cannot stall the watcher."""
    limit = max(0.05, float(CLOUD_SWEEP_TIMEOUT_SECONDS if timeout is None else timeout))
    for stale_key, stale_proc in list(_ACTIVE_CLOUD_PROCS.items()):
        if stale_proc.poll() is not None:
            _ACTIVE_CLOUD_PROCS.pop(stale_key, None)

    key = str(folder)
    prev = _ACTIVE_CLOUD_PROCS.get(key)
    if prev is not None:
        write_log(f"{name}-Listing haengt noch (PID {prev.pid}); ueberspringe diesen Lauf.", "WARN")
        return None

    cmd = [sys.executable, "-c", _CLOUD_LIST_SCRIPT, key, *sorted(SKIP_DIR_NAMES)]
    deadline = time.monotonic() + limit
    with tempfile.TemporaryFile() as out_file, tempfile.TemporaryFile() as err_file:
        proc = subprocess.Popen(
            cmd, stdout=out_file, stderr=err_file, stdin=subprocess.DEVNULL,
        )
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    proc.kill()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        pass
                    if proc.poll() is None:
                        _ACTIVE_CLOUD_PROCS[key] = proc
                    write_log(
                        f"{name}-Listing dauerte laenger als {limit:.0f}s "
                        f"(PID {proc.pid}); ueberspringe diesen Lauf.",
                        "WARN",
                    )
                    return None
                try:
                    rc = proc.wait(timeout=min(_CLOUD_WAIT_SLICE_SECONDS, remaining))
                    break
                except subprocess.TimeoutExpired:
                    touch_heartbeat(phase)
        except BaseException:
            proc.kill()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass
            if proc.poll() is None:
                _ACTIVE_CLOUD_PROCS[key] = proc
            raise

        if rc == 2:
            raise FileNotFoundError(f"Import folder not reachable: {folder}")
        if rc != 0:
            err_file.seek(0)
            detail = err_file.read(400).decode("utf-8", errors="replace").strip()
            write_log(
                f"{name}-Listing fehlgeschlagen (Exit {rc}): {detail or 'ohne Detail'}; "
                "ueberspringe diesen Lauf.",
                "WARN",
            )
            return None
        out_file.seek(0)
        raw = out_file.read()
        if not raw:
            return []
        return [Path(os.fsdecode(part)) for part in raw.split(b"\0") if part]


def run_import(cfg: dict) -> dict:
    if not cfg.get("ImportEnabled"):
        return {"moved": 0, "duplicates": 0, "archive_paths": []}
    inbox = Path(str(cfg["InboxRoot"]))
    archive = Path(str(cfg["SourceRoot"]))
    for p in (inbox, archive):
        if not p.is_dir():
            raise FileNotFoundError(f"Import folder not reachable: {p}")

    # Optionales Ziel fuer Screenshots (z. B. der OneDrive-Screenshots-Ordner).
    # Nicht erreichbar -> Screenshots bleiben wie bisher in inbox/Screenshots.
    screenshots_root: Path | None = None
    raw_shots = str(cfg.get("ScreenshotsRoot") or "").strip()
    if raw_shots:
        screenshots_root = Path(raw_shots)
        try:
            screenshots_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            write_log(f"Screenshots-Ziel {screenshots_root} nicht nutzbar ({exc}); "
                      f"Screenshots bleiben in der Inbox", "WARN")
            screenshots_root = None
        else:
            if not os.access(screenshots_root, os.W_OK | os.X_OK):
                write_log(f"Screenshots-Ziel {screenshots_root} nicht beschreibbar; "
                          f"Screenshots bleiben in der Inbox", "WARN")
                screenshots_root = None

    cloud_sources: list[tuple[Path, str]] = []
    if cfg.get("DropboxRoot"):
        cloud_sources.append((Path(str(cfg["DropboxRoot"])), "Dropbox"))
    if cfg.get("OneDriveRoot"):
        cloud_sources.append((Path(str(cfg["OneDriveRoot"])), "OneDrive"))

    stable_before = datetime.now(timezone.utc) - timedelta(
        minutes=float(cfg.get("StableMinutes", 2.0)))
    moved, dups = 0, 0
    archive_paths: list[str] = []
    sweep_seconds = 0.0
    index = _DestinationIndex()

    listed_sources: list[tuple[str, list[Path] | None]] = []
    for folder, name in cloud_sources:
        write_log(f"Importing stable media from {name} to inbox ...")
        phase = f"import:{name}"
        touch_heartbeat(phase)
        sweep_started = time.monotonic()
        listed_sources.append((name, _list_cloud_files(folder, name, phase)))
        sweep_seconds += time.monotonic() - sweep_started

    for name, files in listed_sources:
        if files is None:
            continue
        phase = f"import:{name}"
        sweep_started = time.monotonic()
        for f in files:
            touch_heartbeat(phase)
            try:
                if not f.is_file() or f.is_symlink() or not is_supported_media(f):
                    continue
                if is_ignorable(f):
                    continue
                if not is_file_ready(f, stable_before):
                    continue
                result, _ = move_media_file(f, inbox, f"{name} -> Inbox", index)
            except OSError as exc:
                write_log(
                    f"{name}-Import abgebrochen ({exc}); ueberspringe Rest dieses Laufs.",
                    "WARN",
                )
                break
            moved += 1 if result == "Moved" else 0
            dups += 1 if result == "Duplicate" else 0
        sweep_seconds += time.monotonic() - sweep_started

    write_log("Sorting inbox ...")
    touch_heartbeat("sort:inbox")
    sort_started = time.monotonic()
    inbox_items: list[tuple[Path, str]] = []
    for f in sorted([p for p in inbox.iterdir() if p.is_file() and not p.is_symlink()]):
        touch_heartbeat("sort:inbox")
        if not is_supported_media(f) or is_ignorable(f) or not is_file_ready(f, stable_before):
            continue
        inbox_items.append((f, media_category(f)))
    gate_url = str(cfg.get("VintedGateUrl") or "").strip()
    gate_token = str(cfg.get("VintedGateToken") or "").strip()
    vinted_root = Path(str(cfg.get("VintedRoot") or "/data/vinted"))
    gate_results: dict[Path, dict] = {}
    if gate_url:
        candidates = [f for f, cat in inbox_items
                      if cat == "Archive" and is_vinted_still(f)
                      and f.stat().st_size <= MAX_UPLOAD_BYTES]
        if candidates:
            gate_results = classify_paths(
                gate_url, candidates, token=gate_token,
                on_progress=lambda _p: touch_heartbeat("sort:inbox"))
    for f, category in inbox_items:
        touch_heartbeat("sort:inbox")
        month: str | None = None

        def _month() -> str:
            nonlocal month
            if month is None:
                month = media_date(f).strftime("%Y.%m")
            return month

        gate = gate_results.get(f)
        action = str(gate.get("action") or "") if gate else ""
        result = dest = None
        handled = False
        if action in ("vinted", "review", "defer"):
            if action == "vinted":
                dest_folder = vinted_root / "_eingang" / _month()
            elif action == "review":
                dest_folder = vinted_root / "_eingang" / "_pruefung"
            else:
                dest_folder = vinted_root / str(gate.get("defer_dir") or "_warteschlange") / _month()
            try:
                result, dest = move_vinted_file(f, dest_folder, f"Vinted: {action}", index)
                handled = True
            except OSError as exc:
                write_log(f"Move nach Vinted fehlgeschlagen ({exc}); "
                          f"{f.name} geht ins Archiv", "WARN")
        if not handled:
            if gate and gate.get("failed"):
                write_log(f"Vinted-Gate nicht erreichbar, {f.name} ins Archiv: "
                          f"{gate.get('reason')}", "WARN")
            if category == "Screenshots" and screenshots_root is not None:
                try:
                    result, dest = move_media_file(
                        f, screenshots_root, f"Sort: {category}", index)
                except OSError as exc:
                    write_log(
                        f"Screenshots-Ziel {screenshots_root} nicht beschreibbar ({exc}); "
                        f"Screenshots bleiben in der Inbox", "WARN")
                    screenshots_root = None
                    result, dest = move_media_file(
                        f, inbox / "Screenshots", f"Sort: {category}", index)
            elif category in ("Screenshots", "Memes"):
                result, dest = move_media_file(
                    f, inbox / category, f"Sort: {category}", index)
            else:
                result, dest = move_media_file(
                    f, archive / _month(), f"Sort: {category}", index)
        if result == "Moved":
            moved += 1
            try:
                if dest is not None and dest.resolve().is_relative_to(archive.resolve()):
                    archive_paths.append(str(dest))
            except OSError:
                pass
        else:
            dups += 1
    sort_seconds = time.monotonic() - sort_started
    sweep_desc = " / ".join(f"{name} sweep" for _, name in cloud_sources) if cloud_sources else "Sweep"
    write_log(f"Import/sort done: {moved} moved, {dups} SHA-256 duplicates removed. "
              f"{sweep_desc} {sweep_seconds:.1f} s, sorting {sort_seconds:.1f} s.", "OK")
    return {"moved": moved, "duplicates": dups, "archive_paths": archive_paths}
