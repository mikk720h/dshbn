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


# what Windows says when it asks (WM_QUERYENDSESSION's lParam)
CLOSE_APP, CRITICAL, LOGOFF = 0x1, 0x40000000, 0x80000000
JUST_NOW = 120                 # seconds: somebody used the PC this recently, so the shutdown was asked for by hand


def asked_first() -> None:
    """Have Windows ask DiscRip before the other programs when it shuts down. HandBrake and MakeMKV run without a
    window, so they aren't asked but closed at their turn: DiscRip has to say "not now" before that."""
    if sys.platform != "win32":
        return
    import ctypes
    try:
        ctypes.windll.kernel32.SetProcessShutdownParameters(0x3FF, 0)
    except (AttributeError, OSError) as exc:
        log.debug("Windows doesn't ask DiscRip first: %s", exc)


def shutdown_by_hand(flags: int) -> bool:
    """Did somebody at the PC ask for this shutdown? Not when they only sign out, when an installer wants DiscRip
    closed, or when nobody is there (Windows restarting for an update)."""
    if flags & (CLOSE_APP | LOGOFF):
        return False
    idle = idle_seconds()
    return idle is None or idle < JUST_NOW


class RestartGuard:
    """Windows asks every program before it restarts or shuts down. While DiscRip works it answers "not
    now", and Windows shows the reason. A restart that is forced (some Windows updates) or a "Restart
    anyway" click can't be stopped by any program."""

    def __init__(self):
        self.reason = ""
        self._hwnd = 0

    @property
    def active(self) -> bool:
        return bool(self.reason)

    def hold(self, hwnd: int, reason: str) -> None:
        """`reason`: what the PC would interrupt; "" lets Windows restart again. Call from the thread that
        made the window."""
        if reason == self.reason and hwnd == self._hwnd:
            return
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.WinDLL("user32")
            user32.ShutdownBlockReasonCreate.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
            user32.ShutdownBlockReasonDestroy.argtypes = [wintypes.HWND]
            if self.reason:
                user32.ShutdownBlockReasonDestroy(self._hwnd)
            if reason and not user32.ShutdownBlockReasonCreate(hwnd, reason):
                log.debug("Windows didn't take the reason to wait with a restart")
        self.reason, self._hwnd = reason, hwnd


def idle_seconds() -> float | None:
    """How long nobody has touched the mouse or keyboard; None when it can't be told (not Windows)."""
    if sys.platform != "win32":
        return None
    import ctypes

    class LastInput(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint), ("time", ctypes.c_uint)]
    info = LastInput(ctypes.sizeof(LastInput), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    return ((ctypes.windll.kernel32.GetTickCount() - info.time) & 0xFFFFFFFF) / 1000


OPENS_AS = "DiscRip"           # the name of that entry in Windows


def open_after_restart(on: bool) -> bool:
    """While encodes wait, Windows is told to open DiscRip once at the next sign-in, so a restart in the night
    doesn't stop the queue. Taken back when the queue is empty or you close DiscRip yourself."""
    if sys.platform != "win32":
        return False
    import winreg
    from discrip import shortcut
    start = shortcut.target()
    path = r"Software\Microsoft\Windows\CurrentVersion\RunOnce"
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            if on and start is not None:
                winreg.SetValueEx(key, OPENS_AS, 0, winreg.REG_SZ, f'"{start}"')
            else:
                winreg.DeleteValue(key, OPENS_AS)
        return on
    except FileNotFoundError:
        return False
    except OSError as exc:
        log.info("Windows couldn't be told to open DiscRip after a restart: %s", exc)
        return False


def restart_waiting() -> bool:
    """A Windows update has been installed and waits for a restart."""
    if sys.platform != "win32":
        return False
    import winreg
    path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY))
        return True
    except OSError:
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
