"""The encode queue with a season on one line: "Firefly season 1: 9 of 14 done", and a click opens it.

The table keeps one row per encode. In a folded season the first visible row stands for all of them, and the
others are hidden."""

from __future__ import annotations

import re
from functools import lru_cache

from discrip.jobqueue import DONE, FAILED, HELD, PENDING, RUNNING

LEAST = 3                                    # fewer episodes than this stay on their own lines
CODE = re.compile(r"^(?P<show>.+?) S(?P<season>\d{2,})E[\d?]")
SHUT, OPEN = "▸ ", "▾ "


def season_of(job) -> tuple[str, int] | None:
    """('Firefly', 1) of an episode's encode; None for a film or an extra."""
    return _season_of(job.label or "") if job.kind == "episode" else None


@lru_cache(maxsize=4096)
def _season_of(label: str) -> tuple[str, int] | None:
    m = CODE.match(label)
    return (m["show"], int(m["season"])) if m else None


def seasons(jobs, hidden) -> dict[int, tuple[tuple, list[int]]]:
    """{row that stands for a season: (its season, the rows that are shown)}, from the rows not `hidden`."""
    found: dict[tuple, list[int]] = {}
    for r, j in enumerate(jobs):
        key = season_of(j)
        if key and not hidden[r]:
            found.setdefault((key[0].lower(), key[1]), []).append(r)
    return {rows[0]: (key, rows) for key, rows in found.items() if len(rows) >= LEAST}


def status_of(jobs) -> str:
    """One word for the season. Green (done) only when all of it is; a failed one shows."""
    states = {"cancelled" if j.cancelled else j.status for j in jobs}
    for s in (FAILED, RUNNING, PENDING, HELD, "cancelled"):
        if s in states:
            return s
    return DONE


def line(jobs) -> str:
    """'Firefly season 1: 9 of 14 done, 1 failed'."""
    show, season = season_of(jobs[0])
    done, failed = (sum(j.status == s and not j.cancelled for j in jobs) for s in (DONE, FAILED))
    cancelled = sum(j.cancelled for j in jobs)
    running = sum(j.status == RUNNING for j in jobs)
    text = f"{show} season {season}: " + ("all " + str(done) + " done" if done == len(jobs)
                                          else f"{done} of {len(jobs)} done")
    return text + (f", {failed} failed" if failed else "") + (f", {cancelled} cancelled" if cancelled else "") + (", 1 encoding" if running and failed else "")
