"""What happens to a file after its encode (checked, then copied into the library), for the window to show:
how far it is, how fast it goes and when something last happened, so a long copy never looks finished or stuck."""

from __future__ import annotations

import time
from collections import deque
from pathlib import Path

QUIET_SECONDS = 10             # nothing copied for this long: the window says so
STUCK_SECONDS = 2 * 60         # ... and this long: it looks stuck (red)
CHUNK = 4 * 1024 * 1024


class Step:
    """One step. `total` is 0 when nobody can say how long it takes (then only the time so far is shown)."""

    WINDOW = 20.0              # the speed is that of the last so many seconds

    def __init__(self, text: str, total: int = 0, clock=time.monotonic):
        self.text, self.total, self.done = text, total, 0
        self.clock = clock
        self.began = self.moved = clock()
        self.retry_at: float | None = None       # the library didn't answer: tried again then (time.time())
        self._seen: deque = deque([(self.began, 0)])

    def add(self, n: int) -> None:
        now = self.clock()
        self.done += n
        self.moved = now
        if now - self._seen[-1][0] >= 0.5:
            self._seen.append((now, self.done))
            while len(self._seen) > 2 and now - self._seen[0][0] > self.WINDOW:
                self._seen.popleft()

    @property
    def fraction(self) -> float | None:
        return min(1.0, self.done / self.total) if self.total else None

    def so_far(self) -> float:
        return self.clock() - self.began

    def quiet(self) -> float:
        """Seconds since something was last copied (0 for a step without a size, or while it waits to try again)."""
        return self.clock() - self.moved if self.total and self.retry_at is None else 0.0

    def speed(self) -> float | None:
        """Bytes a second lately; None while it's too early to say."""
        (t0, d0), (t1, d1) = self._seen[0], self._seen[-1]
        return (d1 - d0) / (t1 - t0) if t1 - t0 >= 2.0 and d1 > d0 else None

    def left(self) -> float | None:
        speed = self.speed()
        return (self.total - self.done) / speed if speed and self.quiet() < QUIET_SECONDS else None


def copy(src: Path, dst: Path, step: Step) -> None:
    """shutil.copyfile that tells `step` how far it is."""
    with open(src, "rb") as a, open(dst, "wb") as b:
        while data := a.read(CHUNK):
            b.write(data)
            step.add(len(data))
