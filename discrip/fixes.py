"""An error with the one button that does what is needed: make room, install the program, get a new key, try again."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

ROOM, INSTALL, KEY, UPDATE, SETTINGS, AGAIN = "room", "install", "key", "update", "settings", "again"


@dataclass(frozen=True)
class Fix:
    do: str
    label: str
    why: str


_RULES = (
    (re.compile(r"not enough space|no space left|disk (?:is )?full|errno 28|winerror 112", re.I),
     Fix(ROOM, "Make room", "There isn't enough free space.")),
    (re.compile(r"version is too old|application .*too old", re.I),
     Fix(UPDATE, "Update MakeMKV", "This MakeMKV is too old to read discs.")),
    (re.compile(r"evaluation period|registration key|key (?:has |is )?(?:expired|invalid)|expired", re.I),
     Fix(KEY, "Get a new key", "MakeMKV's key has run out.")),
    (re.compile(r"(?:MakeMKV|HandBrake|mkvmerge|MKVToolNix|ffprobe)\S*(?: \(\w+\))? (?:was |is |could )?not (?:be )?found",
                re.I), Fix(INSTALL, "Install it", "A program DiscRip needs isn't on this PC.")),
    (re.compile(r"preset .*(?:not found|isn't|doesn't exist|missing)|no preset|configured path .* does not exist", re.I),
     Fix(SETTINGS, "Open Settings", "Something in Settings can't be found.")),
)


def fix_for(error: str) -> Fix:
    """Always one: with nothing better to do, trying again is right more often than not."""
    for rx, fix in _RULES:
        if rx.search(error or ""):
            return fix
    return Fix(AGAIN, "Try again", "")


def leftovers(cfg, jobs) -> list[tuple[Path, int]]:
    """[(raw file, bytes)] in the rip folder whose encode is finished and in the library: DiscRip made them, and
    nothing needs them any more. The biggest first. A raw file another job still uses is left out."""
    from discrip.jobqueue import DONE
    rip = Path(cfg.paths.rip_dir).resolve()
    used = {str(Path(j.src).resolve()).lower() for j in jobs if j.status != DONE and j.src}
    out = {}
    for j in jobs:
        if j.status != DONE or not j.src or not j.dst:
            continue
        src, dst = Path(j.src).resolve(), Path(j.dst)
        try:
            if (str(src).lower() not in used and src.is_relative_to(rip) and src.is_file()
                    and dst.is_file() and dst.stat().st_size > 0 and dst.resolve() != src):
                out[src] = src.stat().st_size
        except OSError:
            continue
    return sorted(out.items(), key=lambda x: -x[1])
