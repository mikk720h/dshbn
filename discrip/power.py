"""Shut the PC down when DiscRip has nothing left to do (opt-in), with a cancelable countdown.

Windows: `shutdown /s /t 60` (Windows shows its own warning; `shutdown /a` cancels).
Linux:   `shutdown -h +1` (`shutdown -c` cancels).
"""

from __future__ import annotations

import subprocess
import sys
import threading

from discrip.logsetup import log

DELAY = 60                     # seconds of warning before the PC goes off
MESSAGE = "DiscRip is done: the PC shuts down in a minute."


def _run(cmd: list[str]) -> bool:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Couldn't run %s: %s", cmd[0], exc)
        return False
    if r.returncode != 0:
        log.warning("%s failed (exit code %d): %s", " ".join(cmd[:2]), r.returncode,
                    (r.stderr or r.stdout or "").strip()[:200])
        return False
    return True


_ES_CONTINUOUS, _ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
_awake = threading.local()


def _set_state(flags: int) -> None:
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(flags)


class keep_awake:
    """`with power.keep_awake(): ...` - Windows doesn't go to sleep meanwhile (the screen may still
    turn off). Nests; per thread, as Windows counts it."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled

    def __enter__(self):
        if self.enabled:
            depth = getattr(_awake, "depth", 0)
            if depth == 0:
                _set_state(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
            _awake.depth = depth + 1
        return self

    def __exit__(self, *exc):
        if self.enabled:
            _awake.depth -= 1
            if _awake.depth == 0:
                _set_state(_ES_CONTINUOUS)
        return False


def schedule_shutdown(delay: int = DELAY, message: str = MESSAGE) -> bool:
    if sys.platform == "win32":
        cmd = ["shutdown", "/s", "/t", str(delay), "/c", message]
        how = "shutdown /a"
    else:
        cmd = ["shutdown", "-h", f"+{max(1, round(delay / 60))}", message]
        how = "shutdown -c"
    ok = _run(cmd)
    if ok:
        log.warning("Everything is done: the PC shuts down in %d s (cancel: %s).", delay, how)
    return ok


def cancel_shutdown() -> bool:
    ok = _run(["shutdown", "/a"] if sys.platform == "win32" else ["shutdown", "-c"])
    if ok:
        log.info("Shutdown cancelled.")
    return ok
