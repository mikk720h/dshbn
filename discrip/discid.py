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


def find_mount_point(device: str) -> Path | None:
    """Where the disc in `device` is mounted: 'E:' on Windows, /dev/sr0 -> /run/media/... on Linux."""
    if not device:
        return None
    if platform.system() == "Windows":
        letter = device.rstrip("\\/")
        p = Path(letter + "\\")
        return p if p.exists() else None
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
