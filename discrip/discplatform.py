"""OS-specific bits: ejecting, waiting for discs, long Windows paths."""

from __future__ import annotations

import platform
import re
import shutil
import threading
from pathlib import Path

from discrip import makemkv, proc
from discrip.logsetup import log
from discrip.robot import Drive
from discrip.tools import Tool

SYSTEM = platform.system()
WIN_MAX_PATH = 260


def eject(drive: Drive | None, source: str = "") -> bool:
    """Eject the disc. Windows: Shell.Application via PowerShell; Linux: eject <device>."""
    device = drive.device if drive else (source[4:] if source.startswith("dev:") else "")
    if not device:
        log.warning("Don't know which device to eject (source %s)", source)
        return False
    if SYSTEM == "Windows":
        letter = re.match(r"^([A-Za-z]):", device)
        if not letter:
            log.warning("Can't eject %s: not a drive letter", device)
            return False
        script = (f"(New-Object -ComObject Shell.Application).Namespace(17).ParseName('{letter.group(1)}:')"
                  f".InvokeVerb('Eject')")
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]
    elif SYSTEM == "Darwin":
        cmd = ["drutil", "eject"]
    else:
        if not shutil.which("eject"):
            log.warning("The 'eject' command isn't installed (package 'eject' / util-linux); not ejecting")
            return False
        cmd = ["eject", device]
    try:
        res = proc.capture(cmd, timeout=60)
    except (OSError, Exception) as exc:  # noqa: BLE001
        log.warning("Eject failed: %s", exc)
        return False
    if res.returncode != 0:
        log.warning("Eject failed: %s", (res.stderr or res.stdout).strip()[:200])
        return False
    log.info("Ejected %s", device)
    return True


def _drive_for(tool: Tool, source: str) -> Drive | None:
    m = re.fullmatch(r"disc:(\d+)", source)
    drives = makemkv.list_drives(tool)
    if m:
        return next((d for d in drives if d.index == int(m.group(1))), None)
    if source.startswith("dev:"):
        dev = source[4:]
        return next((d for d in drives if d.device == dev), None)
    return None


def wait_for_disc(tool: Tool, source: str, interval: float, stop: threading.Event) -> Drive | None:
    """Poll `makemkvcon info disc:9999` until the drive has a disc. None if stopped."""
    announced = False
    while not stop.is_set():
        drive = _drive_for(tool, source)
        if drive is None and not announced:
            log.warning("Drive %s not found; still waiting", source)
        elif drive and drive.has_disc:
            return drive
        if not announced:
            log.info("Waiting for a disc in %s ...", drive.drive_name if drive else source)
            announced = True
        stop.wait(interval)
    return None


def wait_for_removal(tool: Tool, source: str, previous: Drive, interval: float, stop: threading.Event) -> None:
    """Don't rip the same disc twice if ejecting failed: wait until it's gone or changed."""
    announced = False
    while not stop.is_set():
        drive = _drive_for(tool, source)
        if drive is None or not drive.has_disc or drive.disc_name != previous.disc_name:
            return
        if not announced:
            log.info("Remove the disc to continue (or insert the next one).")
            announced = True
        stop.wait(interval)


def long_path(path: Path) -> Path:
    r"""On Windows, paths longer than 260 characters need the \\?\ prefix."""
    if SYSTEM != "Windows":
        return path
    s = str(Path(path).absolute())
    if len(s) < WIN_MAX_PATH or s.startswith("\\\\?\\"):
        return path
    log.warning("Path is longer than %d characters, using a \\\\?\\ path: %s", WIN_MAX_PATH, s)
    return Path("\\\\?\\UNC\\" + s[2:] if s.startswith("\\\\") else "\\\\?\\" + s)
