"""A note that a disc is being ripped, visible to every DiscRip process.

A DiscRip window or `discrip watch` asks MakeMKV about the drive every few seconds. While another
DiscRip process (e.g. `discrip rip` in a terminal) is ripping, that interrupts the drive mid-read
and can stall the rip for minutes on a hard-to-read disc - and Watch mode could even start ripping
the same disc a second time. Each rip leaves a small file in <state dir>/ripping/ while it runs;
the others leave the drive alone while one is there.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from pathlib import Path

from discrip.logsetup import log


def _dir(state_dir: Path) -> Path:
    return Path(state_dir) / "ripping"


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = k32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5                  # access denied: it exists
        try:
            code = wintypes.DWORD()
            return bool(k32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextlib.contextmanager
def ripping(state_dir: Path, source: str):
    """Mark this process as ripping `source` for the duration of the block."""
    path = _dir(state_dir) / f"{os.getpid()}.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"pid": os.getpid(), "source": source, "started": time.time()}), encoding="utf-8")
    except OSError as exc:
        log.debug("could not write the rip marker %s: %s", path, exc)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            path.unlink()


def others(state_dir: Path) -> list[dict]:
    """Rips running in *other* DiscRip processes. Markers of processes that are gone are removed."""
    out = []
    folder = _dir(state_dir)
    if not folder.is_dir():
        return out
    for f in folder.glob("*.json"):
        try:
            entry = json.loads(f.read_text(encoding="utf-8"))
            pid = int(entry.get("pid", 0))
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        if pid == os.getpid():
            continue
        if pid_alive(pid):
            out.append(entry)
        else:
            with contextlib.suppress(OSError):
                f.unlink()                                     # left behind by a crash
    return out
