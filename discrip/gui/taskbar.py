"""What DiscRip shows outside its window: how far the rip or encode is on Windows' taskbar button, and how many
encodes wait on the small icon by the clock."""

from __future__ import annotations

import sys

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter

from discrip.logsetup import log

# Windows' own numbers for a taskbar button's state. It picks the colours itself.
NONE, BUSY, NORMAL, ERROR, PAUSED = 0, 1, 2, 4, 8

_CLSID_TASKBAR = "{56FDF344-FD6D-11D0-958A-006097C9A090}"
_IID_TASKBAR3 = "{EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF}"
_HR_INIT, _SET_VALUE, _SET_STATE = 3, 9, 10        # places in ITaskbarList3's list of functions


class TaskbarProgress:
    """Windows' ITaskbarList3. Anything that goes wrong only means no progress on the button."""

    def __init__(self):
        self._bar = None
        self._off = sys.platform != "win32"

    def _call(self, place: int, types, *args) -> None:
        import ctypes
        table = ctypes.cast(self._bar, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        call = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[place])
        result = call(self._bar, *args)
        if result < 0:
            raise OSError(f"taskbar call {place}: {result & 0xFFFFFFFF:#x}")

    def _open(self) -> None:
        import ctypes
        ole = ctypes.OleDLL("ole32")
        clsid, iid = (ctypes.c_ubyte * 16)(), (ctypes.c_ubyte * 16)()
        ole.CLSIDFromString(ctypes.c_wchar_p(_CLSID_TASKBAR), clsid)
        ole.CLSIDFromString(ctypes.c_wchar_p(_IID_TASKBAR3), iid)
        bar = ctypes.c_void_p()
        ole.CoCreateInstance(clsid, None, 1, iid, ctypes.byref(bar))      # Qt has started COM in this thread
        self._bar = bar
        self._call(_HR_INIT, ())

    def show(self, hwnd: int, state: int, fraction: float = 0.0) -> None:
        if self._off:
            return
        try:
            import ctypes
            from ctypes import wintypes
            if self._bar is None:
                self._open()
            self._call(_SET_STATE, (wintypes.HWND, ctypes.c_int), hwnd, state)
            if state in (NORMAL, ERROR, PAUSED):
                done = int(min(max(fraction, 0.0), 1.0) * 1000)
                self._call(_SET_VALUE, (wintypes.HWND, ctypes.c_ulonglong, ctypes.c_ulonglong), hwnd, done, 1000)
        except (OSError, AttributeError, ValueError) as exc:
            log.debug("No progress on the taskbar button: %s", exc)
            self._off = True


APP_ID = "DiscRip.DiscRip"
_IID_PROPERTY_STORE = "{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}"
_KEY_APP = "{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"               # System.AppUserModel, with these numbers in it:
_COMMAND, _ICON, _NAME, _ID = 2, 3, 4, 5
_RELEASE, _PS_SET, _PS_COMMIT = 2, 6, 7                           # places in IPropertyStore's list of functions


def pin_details(starts, icon) -> list[tuple[int, str]]:
    """What Windows keeps when DiscRip is pinned to the taskbar: what to start, its picture and its name."""
    return [(_COMMAND, f'"{starts}"'), (_ICON, f"{icon},0"), (_NAME, "DiscRip"), (_ID, APP_ID)]


def set_pin(hwnd: int, starts, icon) -> bool:
    """Without this a pinned DiscRip becomes "Python" with Python's icon, and doesn't open DiscRip."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class Key(ctypes.Structure):
            _fields_ = [("fmtid", ctypes.c_ubyte * 16), ("pid", wintypes.DWORD)]

        class Value(ctypes.Structure):                            # a PROPVARIANT holding text
            _fields_ = [("vt", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3),
                        ("text", ctypes.c_wchar_p), ("rest", ctypes.c_void_p)]

        ole, shell = ctypes.OleDLL("ole32"), ctypes.OleDLL("shell32")
        iid, fmtid = (ctypes.c_ubyte * 16)(), (ctypes.c_ubyte * 16)()
        ole.CLSIDFromString(ctypes.c_wchar_p(_IID_PROPERTY_STORE), iid)
        ole.CLSIDFromString(ctypes.c_wchar_p(_KEY_APP), fmtid)
        store = ctypes.c_void_p()
        shell.SHGetPropertyStoreForWindow(wintypes.HWND(hwnd), iid, ctypes.byref(store))
        table = ctypes.cast(store, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        try:
            put = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(Key),
                                     ctypes.POINTER(Value))(table[_PS_SET])
            for pid, text in pin_details(starts, icon):
                put(store, ctypes.byref(Key(fmtid, pid)), ctypes.byref(Value(31, text=text)))    # 31: VT_LPWSTR
            ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p)(table[_PS_COMMIT])(store)
        finally:
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[_RELEASE])(store)
        return True
    except (OSError, AttributeError, ValueError) as exc:
        log.info("Windows didn't take DiscRip's name and icon for pinning: %s", exc)
        return False


def progress_state(rip: float | None, encode: float | None, *, scanning: bool = False, paused: bool = False,
                   trouble: bool = False) -> tuple[int, float]:
    """(state, how far). A rip goes first: that's the one you have to change the disc for."""
    at = rip if rip is not None else encode
    if scanning and not paused:
        return BUSY, 0.0
    if at is None:
        return NONE, 0.0
    return (ERROR if trouble else PAUSED if paused else NORMAL), at


def count_icon(icon: QIcon, count: int, sizes=(16, 20, 24, 32, 48, 64)) -> QIcon:
    """`icon` with the number of waiting encodes in its corner (grey: waiting)."""
    if count <= 0:
        return icon
    text = str(count) if count < 100 else "99"
    out = QIcon()
    for size in sizes:
        pm = icon.pixmap(size, size)
        pm.setDevicePixelRatio(1)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        high = size * 0.66
        wide = high if len(text) == 1 else size * 0.94
        box = QRectF(size - wide, size - high, wide, high)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#30343b"))
        p.drawRoundedRect(box, high * 0.3, high * 0.3)
        font = QFont()
        font.setBold(True)
        font.setPixelSize(max(8, int(high * 0.86)))
        p.setFont(font)
        p.setPen(QColor("white"))
        p.drawText(box, Qt.AlignCenter, text)
        p.end()
        out.addPixmap(pm)
    return out
