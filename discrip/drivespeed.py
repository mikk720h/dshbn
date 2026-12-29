"""Ask the drive to read slower (many drives get through a scratch at low speed) and, afterwards, at full speed
again. Only a request: a drive that doesn't know it goes on as before, and nothing is written to it."""

from __future__ import annotations

import os
import struct
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

from discrip.logsetup import log

FULL = 0xFFFF
SLOW = {"dvd": 2 * 1385, "bluray": 2 * 4495}          # kB a second: DVD 2x, Blu-ray 2x
_IOCTL_CDROM_SET_SPEED = 0x00024060
AGAIN = 25.0                 # seconds: asked once more when MakeMKV has opened the disc (it may set its own speed)


def _windows(letter: str, speed: int) -> bool:
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                              wintypes.DWORD, wintypes.HANDLE]
    k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID,
                                  wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k.CreateFileW(f"\\\\.\\{letter}:", 0x80000000, 3, None, 3, 0, None)       # read, shared with MakeMKV
    if h in (None, wintypes.HANDLE(-1).value):
        return False
    try:
        # CDROM_SET_SPEED: request type 0, read speed, write speed, rotation 0
        data = ctypes.create_string_buffer(struct.pack("<IHHI", 0, speed, FULL, 0), 12)
        got = wintypes.DWORD()
        return bool(k.DeviceIoControl(h, _IOCTL_CDROM_SET_SPEED, data, 12, None, 0, ctypes.byref(got), None))
    finally:
        k.CloseHandle(h)


def _linux(device: str, speed: int, kind: str) -> bool:
    import fcntl
    fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    try:
        fcntl.ioctl(fd, 0x5322, 0 if speed == FULL else 2)        # CDROM_SELECT_SPEED, in x (0 = as fast as it can)
        return True
    finally:
        os.close(fd)


def ask(sc, speed: int) -> bool:
    """Never raises. `sc`: the scan, whose drive letter (sc.mount) or device is asked."""
    try:
        if sys.platform == "win32":
            letter = Path(sc.mount).drive.rstrip(":") if sc.mount else ""
            ok = bool(letter) and _windows(letter, speed)
        elif sys.platform == "linux" and str(sc.source).startswith("dev:"):
            ok = _linux(str(sc.source)[4:], speed, sc.kind or "")
        else:
            ok = False
    except Exception as exc:  # noqa: BLE001 - only a request
        log.debug("the drive's speed wasn't changed: %s", exc)
        return False
    return ok


@contextmanager
def slower(sc, on: bool = True):
    """While the block runs the drive is asked to read slowly; then at full speed again."""
    if not on or not str(getattr(sc, "source", "")).startswith(("disc:", "dev:")):
        yield
        return
    speed, done = SLOW.get(getattr(sc, "kind", "") or "", SLOW["dvd"]), threading.Event()
    if ask(sc, speed):
        log.info("The drive is asked to read slower, to get through the bad spot")

    def again():
        if not done.wait(AGAIN):
            ask(sc, speed)
    t = threading.Thread(target=again, name="drive-speed", daemon=True)
    t.start()
    try:
        yield
    finally:
        done.set()
        ask(sc, FULL)
