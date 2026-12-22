"""TheDiscDB ContentHash: identify a disc from its video file sizes (no decryption needed).

Algorithm (Optical Disc Manifest spec v1, section 4.1 "thediscdb-content-hash", reference
implementation tests/Get-ContentHash.ps1 in github.com/TheDiscDb/optical-disc-manifest, and
HashingExtensions.CalculateHash in github.com/TheDiscDb/web):
  1. select files, case-insensitive:
       DVD:   VIDEO_TS/*  ending in .VOB, .IFO or .BUP
       other: BDMV/STREAM/*  ending in .m2ts  (BDMV/BACKUP/ and .ssif excluded)
  2. key each file by its bare file name, sort keys ordinally (byte/code-unit order)
  3. concatenate every size as an 8-byte little-endian signed int64, nothing in between
  4. MD5, rendered as 32 uppercase hex characters
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import struct
from collections.abc import Iterable
from pathlib import Path

from discrip.logsetup import log

DVD_EXTS = (".vob", ".ifo", ".bup")


def select_files(files: Iterable[tuple[str, int]], is_dvd: bool) -> list[tuple[str, int]]:
    """files: (path relative to disc root with '/' separators, size). Returns (name, size) sorted."""
    picked = []
    for path, size in files:
        p = path.replace("\\", "/").lstrip("/")
        low = p.lower()
        if is_dvd:
            ok = low.startswith("video_ts/") and low.endswith(DVD_EXTS)
        else:
            ok = low.startswith("bdmv/stream/") and low.endswith(".m2ts") and not low.startswith("bdmv/backup/")
        if ok:
            picked.append((p.rsplit("/", 1)[-1], int(size)))
    # Ordinal sort: C#'s StringComparer.Ordinal compares UTF-16 code units.
    picked.sort(key=lambda item: item[0].encode("utf-16-be"))
    return picked


def content_hash(files: Iterable[tuple[str, int]], is_dvd: bool) -> str | None:
    picked = select_files(files, is_dvd)
    if not picked:
        return None
    md5 = hashlib.md5()
    for _, size in picked:
        md5.update(struct.pack("<q", size))
    return md5.hexdigest().upper()


def disc_kind(root: Path) -> str | None:
    """'bluray' | 'dvd' | None, by looking for BDMV / VIDEO_TS (any case)."""
    try:
        names = {p.name.upper(): p for p in root.iterdir() if p.is_dir()}
    except OSError:
        return None
    if "BDMV" in names:
        return "bluray"
    if "VIDEO_TS" in names:
        return "dvd"
    return None


def scan_files(root: Path) -> list[tuple[str, int]]:
    out = []
    for dirpath, _dirs, filenames in os.walk(root):
        for fn in filenames:
            full = Path(dirpath) / fn
            try:
                size = full.stat().st_size
            except OSError:
                continue
            out.append((full.relative_to(root).as_posix(), size))
    return out


def hash_mounted_disc(root: Path) -> tuple[str | None, str | None]:
    """Return (content_hash, kind) for a mounted disc, or (None, None)."""
    kind = disc_kind(root)
    if kind is None:
        return None, None
    # Only walk the folder that matters: a full walk of a UHD disc is still quick, but why bother.
    sub = next((p for p in root.iterdir() if p.name.upper() == ("VIDEO_TS" if kind == "dvd" else "BDMV")), None)
    files = [(f"{sub.name}/{rel}", size) for rel, size in scan_files(sub)] if sub else []
    return content_hash(files, kind == "dvd"), kind


def find_mount_point(device: str, label: str = "") -> Path | None:
    """Where the disc in `device` is mounted: 'E:' on Windows, /dev/sr0 -> /run/media/... on Linux."""
    if platform.system() == "Windows":
        return _windows_disc_root(device, label)
    if not device:
        return None
    try:
        real = os.path.realpath(device)
        with open("/proc/mounts", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and os.path.realpath(parts[0]) == real:
                    return Path(parts[1].replace("\\040", " "))
    except OSError as exc:
        log.debug("cannot read /proc/mounts: %s", exc)
    return None


# --------------------------------------------------------------------------- Windows drive letters

def pick_cdrom_letter(drives: list[tuple[str, int, str]], device: str, label: str) -> str | None:
    """drives: (letter, GetDriveType, volume label). MakeMKV's DRV device is usually 'E:'; if
    not, take the optical drive whose volume label matches the disc, or the only optical drive."""
    m = re.match(r"^([A-Za-z]):", device or "")
    if m:
        return m.group(1).upper()
    optical = [d for d in drives if d[1] == 5]  # DRIVE_CDROM
    by_label = [d for d in optical if label and d[2].strip().lower() == label.strip().lower()]
    if len(by_label) == 1:
        return by_label[0][0]
    return optical[0][0] if len(optical) == 1 else None


def _windows_drives() -> list[tuple[str, int, str]]:
    import ctypes
    k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    out = []
    mask = k32.GetLogicalDrives()
    for i in range(26):
        if not mask & (1 << i):
            continue
        letter = chr(65 + i)
        root = f"{letter}:\\"
        dtype = k32.GetDriveTypeW(root)
        buf = ctypes.create_unicode_buffer(261)
        ok = k32.GetVolumeInformationW(root, buf, 261, None, None, None, None, 0)
        out.append((letter, dtype, buf.value if ok else ""))
    return out


def _windows_disc_root(device: str, label: str) -> Path | None:
    try:
        letter = pick_cdrom_letter(_windows_drives(), device, label)
    except (OSError, AttributeError) as exc:
        log.debug("drive letter lookup failed: %s", exc)
        return None
    if not letter:
        return None
    root = Path(f"{letter}:\\")
    return root if root.exists() else None


def disc_year(mount) -> int | None:
    """The year the disc was made, from the dates of its own files (VIDEO_TS / BDMV): a show or
    film is never newer than its disc. None when the disc isn't mounted or the dates look wrong."""
    import time as _time
    from pathlib import Path as _P
    if mount is None:
        return None
    root = _P(mount)
    years = []
    for folder in ("VIDEO_TS", "BDMV", "BDMV/PLAYLIST"):
        try:
            for p in (root / folder).iterdir():
                if p.is_file():
                    years.append(_time.localtime(p.stat().st_mtime).tm_year)
        except OSError:
            continue
    this_year = _time.localtime().tm_year
    years = [y for y in years if 1995 <= y <= this_year]     # DVDs began in 1995; no dates from the future
    if not years:
        return None
    return max(set(years), key=years.count)                  # the date most files share


# A disc label that says nothing about the film: the name a disc-authoring program gives when nobody
# typed one. Such a label is no use for a search, so the Blu-ray's own title (below) is used instead.
_GENERIC_LABEL = re.compile(
    r"(?:disc|disk|bd|bd_?rom|bluray|blu_?ray|bd_?video|dvd|dvd_?video|dvd_?rom|video|movie|feature|film|"
    r"volume|vol|untitled|no_?name|new_?volume|logical_?volume_?id|cdrom|main|title)?[ _\-.]*\d*",
    re.IGNORECASE)


def is_generic_label(label: str) -> bool:
    """True for 'DISC1', 'BD_ROM', 'BLURAY', 'VOLUME_1', '20101103' or an empty label."""
    return _GENERIC_LABEL.fullmatch((label or "").strip()) is not None


# Blu-ray titles in the disc's own metadata, BDMV/META/DL/bdmt_<language>.xml: <di:name>Alien</di:name>.
# English first, then Danish, then any other language.
META_LANGUAGES = ("eng", "dan")


def meta_title(mount) -> str | None:
    """The title a Blu-ray gives itself in BDMV/META/DL (what a player shows in its menu), or None
    for a DVD, a Blu-ray without it, or a disc that isn't mounted."""
    if mount is None:
        return None
    folder = Path(mount) / "BDMV" / "META" / "DL"
    try:
        files = {p.name.lower(): p for p in folder.iterdir() if p.is_file()}
    except OSError:
        return None
    order = [f"bdmt_{lang}.xml" for lang in META_LANGUAGES]
    order += sorted(n for n in files if n.startswith("bdmt_") and n.endswith(".xml") and n not in order)
    for name in order:
        p = files.get(name)
        if p is None:
            continue
        try:
            text = p.read_bytes()[:200_000].decode("utf-8", "replace")
        except OSError:
            continue
        m = re.search(r"<(?:\w+:)?name>\s*([^<]+?)\s*</(?:\w+:)?name>", text)
        if m:
            import html
            title = re.sub(r"\s+", " ", html.unescape(m.group(1))).strip()
            if title and not is_generic_label(title):
                return title
    return None
