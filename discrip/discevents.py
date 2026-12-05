"""Windows says when a disc goes in or comes out (WM_DEVICECHANGE to every top-level window).

Watch waits on that instead of asking MakeMKV every few seconds: every MakeMKV question spins the disc
up (a scan sound). A hidden window in its own thread listens; `listener()` is None where that can't work
(not Windows, or the window couldn't be made) and the caller polls as before.
"""

from __future__ import annotations

import os
import sys
import threading

from discrip.logsetup import log

WM_DEVICECHANGE = 0x0219
DBT_DEVICEARRIVAL = 0x8000
DBT_DEVICEREMOVECOMPLETE = 0x8004
DBT_DEVTYP_VOLUME = 2


class DiscEvents:
    """`changed` is set whenever a volume (a disc, also a USB stick) arrives or goes away."""

    def __init__(self):
        self.changed = threading.Event()
        self._ready = threading.Event()
        self.ok = False
        self.hwnd = None
        threading.Thread(target=self._run, name="disc-events", daemon=True).start()
        self._ready.wait(5)

    def note(self, wparam: int, lparam: int) -> None:
        """One WM_DEVICECHANGE: a volume arrived or went away -> `changed`."""
        import ctypes
        if wparam in (DBT_DEVICEARRIVAL, DBT_DEVICEREMOVECOMPLETE) and lparam:
            if ctypes.c_uint32.from_address(lparam + 4).value == DBT_DEVTYP_VOLUME:   # dbch_devicetype
                self.changed.set()

    def _run(self):
        try:
            import ctypes
            from ctypes import wintypes
            user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
            LRESULT = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
            user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.DefWindowProcW.restype = LRESULT
            user32.CreateWindowExW.restype = wintypes.HWND
            user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                               ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                               wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
            kernel32.GetModuleHandleW.restype = wintypes.HMODULE

            def proc(hwnd, msg, wparam, lparam):
                if msg == WM_DEVICECHANGE:
                    try:
                        self.note(wparam, lparam)
                    except Exception:  # noqa: BLE001 - never let a stray message break the loop
                        pass
                    return 1
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._proc = WNDPROC(proc)                       # kept alive as long as the window
            hinst = kernel32.GetModuleHandleW(None)
            class WNDCLASSW(ctypes.Structure):                # not in ctypes.wintypes
                _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                            ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                            ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                            ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]
            user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._proc
            wc.hInstance = hinst
            wc.lpszClassName = f"DiscRipDiscEvents{id(self)}"
            if not user32.RegisterClassW(ctypes.byref(wc)):
                raise OSError("RegisterClassW failed")
            # a hidden top-level window (not a message-only one: those don't get the broadcast)
            self.hwnd = user32.CreateWindowExW(0, wc.lpszClassName, "DiscRip disc events", 0, 0, 0, 0, 0,
                                               None, None, hinst, None)
            if not self.hwnd:
                raise OSError("CreateWindowExW failed")
            self.ok = True
        except Exception as exc:  # noqa: BLE001
            log.debug("No Windows disc events (%s); Watch checks the drive on a timer", exc)
            self._ready.set()
            return
        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


_listener: DiscEvents | None = None
_lock = threading.Lock()


def listener() -> DiscEvents | None:
    """The process-wide listener, started on first use. None off Windows, if it couldn't start, or with
    DISCRIP_DISC_EVENTS=0 (back to checking the drive every poll_interval_seconds; the tests use that)."""
    global _listener
    if sys.platform != "win32" or os.environ.get("DISCRIP_DISC_EVENTS", "1") == "0":
        return None
    with _lock:
        if _listener is None:
            _listener = DiscEvents()
        return _listener if _listener.ok else None
