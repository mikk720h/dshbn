"""Let VLC play Blu-ray discs, with the MakeMKV that is already on this PC.

VLC can show a Blu-ray but not unlock it. MakeMKV comes with a file made for that (libmmbd64.dll, or
libmmbd.dll for a 32-bit VLC), which asks MakeMKV to unlock the disc, and VLC looks for it in its own folder.
So that file is copied there; no list of disc keys is downloaded. It is always called libmmbd.dll in VLC's
folder: under the name libmmbd64.dll, VLC loads it again and again without end when a disc can't be unlocked
(an expired MakeMKV key, say) instead of giving up. VLC's folder belongs to Windows' administrator, so Windows asks for permission once.

It works as long as MakeMKV itself does (a key or its beta period). After a VLC or MakeMKV update, Set up
this PC puts the right files back."""

from __future__ import annotations

import base64
import filecmp
import struct
import subprocess
import sys
from pathlib import Path
from typing import Callable

from discrip import proc
from discrip.logsetup import log


ALREADY = "already set up"         # how set_up() ends its line when nothing was changed
NAME = "libmmbd.dll"               # what the file is called in VLC's folder, for a 64-bit VLC too
LOOPS = "libmmbd64.dll"            # the name that makes VLC go round in circles


def bits(program: Path) -> int:
    """32 or 64: what a Windows program or .dll was built for (0 = not one)."""
    try:
        with open(program, "rb") as f:
            head = f.read(64)
            if head[:2] != b"MZ":
                return 0
            f.seek(struct.unpack_from("<I", head, 0x3C)[0])
            mark = f.read(6)
    except (OSError, struct.error):
        return 0
    if mark[:4] != b"PE\0\0":
        return 0
    return {0x8664: 64, 0xAA64: 64, 0x014C: 32}.get(struct.unpack_from("<H", mark, 4)[0], 0)


def helper(makemkv_dir: Path, vlc: Path) -> Path | None:
    """MakeMKV's file for this VLC: it has to be built for the same 32 or 64 bits."""
    name = {64: "libmmbd64.dll", 32: "libmmbd.dll"}.get(bits(vlc))
    path = Path(makemkv_dir) / name if name else None
    return path if path is not None and path.is_file() else None


def _same(a: Path, b: Path) -> bool:
    try:
        return filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def is_set_up(source: Path, vlc: Path) -> bool:
    folder = Path(vlc).parent
    return _same(source, folder / NAME) and not _same(source, folder / LOOPS)


def _quote(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def copy_script(source: Path, vlc_dir: Path) -> str:
    """PowerShell that puts MakeMKV's file in VLC's folder, as libmmbd.dll, and takes away a copy of it that an
    earlier DiscRip put there as libmmbd64.dll."""
    old = Path(vlc_dir) / LOOPS
    remove = f"; Remove-Item -LiteralPath {_quote(old)} -Force -ErrorAction Stop" if _same(source, old) else ""
    return (f"try {{ Copy-Item -LiteralPath {_quote(source)} -Destination {_quote(Path(vlc_dir) / NAME)} "
            f"-Force -ErrorAction Stop{remove} }} catch {{ exit 1 }}")


def _run_as_admin(script: str) -> int:
    """Run it with Windows' "Do you want to allow…" question. 0 = done, 1 = failed, 5 = you said no."""
    code = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    outer = ("try { $p = Start-Process powershell -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList "
             f"'-NoProfile','-NonInteractive','-EncodedCommand','{code}'; exit $p.ExitCode }} catch {{ exit 5 }}")
    return proc.capture(["powershell", "-NoProfile", "-Command", outer], timeout=300).returncode


def set_up(makemkv: Path | None, vlc: Path | None, run: Callable[[str], int] = _run_as_admin) -> tuple[bool, str]:
    """(worked, a line saying what happened). `makemkv`: makemkvcon's own path. Never raises."""
    what = "Blu-ray in VLC"
    if sys.platform != "win32":
        return False, f"{what}: this is only for Windows"
    if vlc is None:
        return False, f"{what}: VLC isn't installed. Tick VLC and press Start again."
    if makemkv is None:
        return False, f"{what}: MakeMKV isn't installed, and it's what unlocks the discs. Tick MakeMKV and press Start again."
    vlc = Path(vlc)
    source = helper(Path(makemkv).parent, vlc)
    if source is None:
        return False, f"{what}: MakeMKV's file for VLC wasn't found in {Path(makemkv).parent}. Updating MakeMKV may help."
    if is_set_up(source, vlc):
        return True, f"{what}: {ALREADY}"
    try:
        code = run(copy_script(source, vlc.parent))
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{what}: {exc}"
    if is_set_up(source, vlc):
        log.info("%s: %s is in %s as %s", what, source.name, vlc.parent, NAME)
        return True, f"{what}: VLC can now open Blu-ray discs by itself (Media → Open Disc → Blu-ray). Keep MakeMKV installed: " \
                     "VLC uses it to unlock them"
    if code == 5:
        return False, f"{what}: Windows needs your permission to change VLC's folder. Press Start again and answer Yes."
    return False, f"{what}: MakeMKV's file couldn't be put in {vlc.parent}. Close VLC and try again."
