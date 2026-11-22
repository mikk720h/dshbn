"""A dependency-free one-line progress bar."""

from __future__ import annotations

import shutil
import sys
import threading
import time


def fmt_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class EtaEstimator:
    """Guesses the time left from how fast the fraction has been moving.

    The clock starts at the first update, so time spent before (scanning, waiting) doesn't
    count. If the fraction goes backwards (a new title started), it starts over.
    """

    def __init__(self, min_progress: float = 0.01, min_seconds: float = 3.0, clock=time.monotonic):
        self.min_progress = min_progress
        self.min_seconds = min_seconds
        self.clock = clock
        self.reset()

    def reset(self) -> None:
        self._t0: float | None = None
        self._f0 = 0.0
        self._last = 0.0

    def update(self, fraction: float) -> float | None:
        """Returns the seconds left, or None while it's too early to guess."""
        fraction = max(0.0, min(1.0, fraction))
        now = self.clock()
        if self._t0 is None or fraction < self._last - 0.02:
            self._t0, self._f0 = now, fraction
        self._last = fraction
        done = fraction - self._f0
        elapsed = now - self._t0
        if fraction >= 1.0:
            return 0.0
        if done < self.min_progress or elapsed < self.min_seconds:
            return None
        return elapsed / done * (1.0 - fraction)


PULSE = "<=>"


def pulse_track(width: int, now: float) -> str:
    """The empty part of a bar with PULSE bouncing to and fro in it (moves 4 cells a second)."""
    if width < len(PULSE) + 1:
        return "-" * max(0, width)
    span = width - len(PULSE)
    step = int(now * 4) % (2 * span)
    pos = step if step <= span else 2 * span - step
    return "-" * pos + PULSE + "-" * (span - pos)


SPINNER = "|/-\\"


def spinner(now: float) -> str:
    """One frame of a spinner that turns about 4 times a second."""
    return SPINNER[int(now * 4) % len(SPINNER)]


_active: "ProgressBar | None" = None


def clear_active() -> None:
    """Called by the console log handler so log lines don't land on top of a bar."""
    bar = _active
    if bar is not None:
        bar.clear()


class ProgressBar:
    """Redraws one line on stderr. Only draws when stderr is a terminal; thread-safe."""

    def __init__(self, label: str, stream=None, min_interval: float = 0.2):
        self.label = label
        self.stream = stream or sys.stderr
        self.enabled = hasattr(self.stream, "isatty") and self.stream.isatty()
        self.min_interval = min_interval
        self.start = time.monotonic()
        self._last_draw = 0.0
        self._lock = threading.Lock()
        self.fraction = 0.0
        self.suffix = ""
        self._visible = False

    def update(self, fraction: float, suffix: str = "", eta: float | None = None, pulse: bool = False) -> None:
        """pulse: the drive is busy without progress (a hard spot): a marker slides along the empty
        part of the bar so it is plain that it is working. The percentage stays the real one."""
        fraction = max(0.0, min(1.0, fraction))
        self.fraction, self.suffix = fraction, suffix
        if not self.enabled:
            return
        now = time.monotonic()
        if now - self._last_draw < self.min_interval and fraction < 1.0:
            return
        self._last_draw = now
        if eta is None and fraction > 0.01:
            elapsed = now - self.start
            eta = elapsed / fraction - elapsed
        width = shutil.get_terminal_size((80, 20)).columns
        info = f" {fraction * 100:5.1f}%  ETA {fmt_duration(eta)} {suffix}".rstrip()
        bar_w = max(10, width - len(self.label) - len(info) - 4)
        filled = int(bar_w * fraction)
        line = f"{self.label} [{'#' * filled}{pulse_track(bar_w - filled, now) if pulse else '-' * (bar_w - filled)}]{info}"
        global _active
        with self._lock:
            self.stream.write("\r" + line[: width - 1])
            self.stream.flush()
            self._visible = True
            _active = self

    def clear(self) -> None:
        """Erase the bar (call before logging so messages don't mix with it)."""
        if self.enabled and self._visible:
            with self._lock:
                width = shutil.get_terminal_size((80, 20)).columns
                self.stream.write("\r" + " " * (width - 1) + "\r")
                self.stream.flush()
                self._visible = False

    def done(self) -> None:
        if self.enabled and self._visible:
            self.update(1.0, self.suffix)
            with self._lock:
                self.stream.write("\n")
                self.stream.flush()
                self._visible = False
        global _active
        if _active is self:
            _active = None
