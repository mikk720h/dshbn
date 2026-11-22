"""OS-specific bits: ejecting and waiting for discs (long Windows paths: naming.long_path)."""

from __future__ import annotations

import platform
import re
import shutil
import threading
from collections.abc import Callable

from discrip import makemkv, proc
from discrip.logsetup import log
from discrip.robot import Drive
from discrip.tools import Tool

SYSTEM = platform.system()


def eject(drive: Drive | None, source: str = "") -> bool:
    """Eject the disc. Windows: Shell.Application via PowerShell; Linux: eject <device>."""
    device = drive.device if drive else (source[4:] if source.startswith("dev:") else "")
    if not device and not (SYSTEM == "Windows" and drive):
        log.warning("Don't know which device to eject (source %s)", source)
        return False
    if SYSTEM == "Windows":
        from discrip.discid import _windows_drives, pick_cdrom_letter
        try:
            letter = pick_cdrom_letter(_windows_drives(), device, drive.disc_name if drive else "")
        except (OSError, AttributeError):
            letter = None
        if not letter:
            log.warning("Can't eject %s: no matching drive letter", device)
            return False
        script = (f"(New-Object -ComObject Shell.Application).Namespace(17).ParseName('{letter}:')"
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


def _hold_off(busy: Callable[[], bool] | None, said: list[bool]) -> bool:
    """True while another DiscRip process is ripping: don't ask MakeMKV about the drive then (it
    interrupts that rip's reads, and the disc in the drive is already being ripped)."""
    if busy is None or not busy():
        said[0] = False
        return False
    if not said[0]:
        log.info("Another DiscRip is ripping a disc; waiting until it is done before checking the drive")
        said[0] = True
    return True


def wait_for_disc(tool: Tool, source: str, interval: float, stop: threading.Event,
                  busy: Callable[[], bool] | None = None) -> Drive | None:
    """Poll `makemkvcon info disc:9999` until the drive has a disc. None if stopped.
    `busy`: True while another process is ripping (the drive is left alone then)."""
    announced, holding = False, [False]
    while not stop.is_set():
        if _hold_off(busy, holding):
            stop.wait(interval)
            continue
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


def wait_for_removal(tool: Tool, source: str, previous: Drive, interval: float, stop: threading.Event,
                     busy: Callable[[], bool] | None = None) -> None:
    """Don't rip the same disc twice if ejecting failed: wait until it's gone or changed."""
    announced, holding = False, [False]
    while not stop.is_set():
        if _hold_off(busy, holding):
            stop.wait(interval)
            continue
        drive = _drive_for(tool, source)
        if drive is None or not drive.has_disc or drive.disc_name != previous.disc_name:
            return
        if not announced:
            log.info("Remove the disc to continue (or insert the next one).")
            announced = True
        stop.wait(interval)
