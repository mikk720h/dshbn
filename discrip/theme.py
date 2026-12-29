"""Where do the episodes start in a long title without chapter marks? Every episode plays the same
opening music. So: listen to the start of the first episode and around each place an episode should
begin, find the half minute of sound that comes back in all of them, and cut in the silence nearest to
as long before it as in the first episode. When it isn't clear, nothing is cut (None).
"""

from __future__ import annotations

import math
from typing import Callable

from discrip.dubmatch import STEP, loudness
from discrip.logsetup import log

THEME = 30.0            # seconds of music looked for
HEAD = 420.0            # the opening comes within the first 7 minutes
DRIFT = 150.0           # an episode starts at most this far from an even share of the title
SAME = 0.8              # how alike (1 = the same) the music has to be
QUIET_NEAR = 25.0       # the cut is a silence this close to where the music says
QUIET = 1.6             # log loudness (dubmatch.loudness): below this is silence
MIN_SILENCE = 0.5


def available() -> bool:
    from discrip import vlcplay
    return bool(vlcplay.find_vlc())


def _alike(a: list[float], curve: list[float], at: int) -> float:
    """Correlation of `a` (mean 0, length 1) with the curve from `at` on."""
    b = curve[at:at + len(a)]
    mean = sum(b) / len(b)
    norm = math.sqrt(sum((x - mean) ** 2 for x in b))
    return sum(x * y for x, y in zip(a, b)) / norm if norm > 1e-6 else 0.0


def _template(curve: list[float], at: int, n: int) -> list[float] | None:
    part = curve[at:at + n]
    mean = sum(part) / n
    norm = math.sqrt(sum((x - mean) ** 2 for x in part))
    if norm < 0.15 * math.sqrt(n):               # nearly even: silence or a drone tells nothing
        return None
    return [(x - mean) / norm for x in part]


def _best(tpl, curve) -> tuple[float, int]:
    return max(((_alike(tpl, curve, i), i) for i in range(len(curve) - len(tpl) + 1)), default=(0.0, 0))


def _smooth(curve: list[float]) -> list[float]:
    """Each step with its neighbours, so the music needn't start on the same quarter of a second."""
    return [sum(part) / len(part) for i in range(len(curve)) if (part := curve[max(0, i - 1):i + 2])]


def _silence(curve: list[float], at: int) -> int | None:
    """The middle of the longest silence near step `at` (the nearest of equals)."""
    near = int(QUIET_NEAR / STEP)
    lo, hi = max(0, at - near), min(len(curve), at + near)
    best, i = None, lo
    while i < hi:
        if curve[i] >= QUIET:
            i += 1
            continue
        j = i
        while j < len(curve) and curve[j] < QUIET:
            j += 1
        if (j - i) * STEP >= MIN_SILENCE:
            rank = (j - i, -abs((i + j) // 2 - at))
            if best is None or rank > best[0]:
                best = (rank, (i + j) // 2)
        i = j
    return best[1] if best else None


def find_starts(decode: Callable[[float, float], list[int]], total: float, count: int,
                min_episode: float, max_episode: float) -> list[float] | None:
    """The seconds where episodes 2, 3, ... `count` start, or None when it can't be told.
    decode(start, seconds) -> mono samples of the title's sound (dubmatch.vlc_decode)."""
    each = total / count
    if count < 2 or each < 2 * DRIFT:
        return None
    n = int(THEME / STEP)
    head = loudness(decode(0.0, min(HEAD, each)))
    if len(head) < 2 * n:
        return None
    head = _smooth(head)
    windows = []
    for i in range(1, count):
        a = i * each - DRIFT
        curve = loudness(decode(a, min(2 * DRIFT + HEAD, total - a)))
        if len(curve) < n:
            return None
        windows.append((a, curve, _smooth(curve)))
    best = None
    for at in range(0, len(head) - n + 1, int(10 / STEP)):
        tpl = _template(head, at, n)
        if tpl is None:
            continue
        hits = []
        for _, _, curve in windows:
            hit = _best(tpl, curve)
            if hit[0] < SAME:
                break
            hits.append(hit)
        else:
            worst = min(h[0] for h in hits)
            if best is None or worst > best[0]:
                best = (worst, at, [h[1] for h in hits])
    if best is None:
        log.info("The same music doesn't come back at the start of every episode")
        return None
    cuts = []
    for (start, curve, _), pos in zip(windows, best[2]):
        cut = _silence(curve, pos - best[1])
        if cut is None:
            log.info("No silence where an episode should start (%d s)", start + (pos - best[1]) * STEP)
            return None
        cuts.append(start + cut * STEP)
    lengths = [b - a for a, b in zip([0.0, *cuts], [*cuts, total])]
    if not all(min_episode <= x <= max_episode for x in lengths) or max(lengths) > 1.25 * min(lengths):
        log.info("The music gives episodes of uneven lengths: %s", ", ".join(f"{x / 60:.0f} min" for x in lengths))
        return None
    return cuts
