"""The film's length against TMDB's, and films split over two discs.

**Length check.** Before a film is ripped, its main title is compared with the film's runtime on
TMDB (IMDb when TMDB doesn't know it). A main title much shorter than the film is the wrong
playlist or the wrong cut: when DiscRip picked the title itself and another title on the disc has
the film's length, it takes that one; otherwise the disc is flagged, so you check it.

**Two-disc films.** Old DVDs of long films (Gone with the Wind, Ben-Hur, Lawrence of Arabia) hold
half the film on each disc. A main title about half the film's length (or a label saying disc 1,
when it is clearly short) is filed as "Name (Year) - part1.mkv"; the next disc of the same film as
"- part2". Jellyfin and Plex already play part1 + part2 as one film. When both are encoded, they are
joined into one "Name (Year).mkv" (mkvmerge, nothing re-encoded) and the parts are deleted.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from discrip.logsetup import log

TOO_SHORT_MIN = 6 * 60          # a main title this much shorter than the film (and...)
TOO_SHORT_RATIO = 0.10          # ...this share of it) is not the whole film
PART_RANGE = (0.30, 0.75)       # a main title this share of the film may be one disc of two
HALF_RANGE = (0.38, 0.62)       # ...and this share is half a film even without "disc 1" in the label
_DISC_NO = re.compile(r"(?:^|[\s_.-])(?:DISC|DISK|D|PART|PT|CD)[\s_.-]?(\d)(?:$|[\s_.-])", re.IGNORECASE)


@dataclass
class Check:
    runtime: int = 0             # the film's runtime on TMDB/IMDb, seconds (0 = unknown)
    source: str = ""
    verdict: str = "unknown"     # unknown | ok | short | switched | part1 | part2
    note: str = ""
    first: object = None         # part2: the queued part 1 (a Job)


def label_disc(label: str) -> int | None:
    """'GONE_WITH_THE_WIND_D1' -> 1, 'BEN_HUR_DISC_2' -> 2."""
    m = _DISC_NO.search(label or "")
    return int(m.group(1)) if m else None


def runtime(cfg, name: str, year: int | None) -> tuple[int, str]:
    """(the film's runtime in seconds, "TMDB" | "IMDb"); (0, "") when neither knows it."""
    from discrip import lookup
    if not name:
        return 0, ""
    found = []
    if cfg.tmdb.api_key:
        found = [f for f in lookup._tmdb_movies(cfg.tmdb.api_key, name) if f.minutes]
    if not found and cfg.imdb.enabled:
        found = [f for f in lookup._imdb_movies(cfg.cache_dir, name) if f.minutes]
    if year:
        found = [f for f in found if f.year and abs(f.year - year) <= 1]
    if not found:
        return 0, ""
    best = max(found, key=lambda f: f.popularity)
    return best.minutes * 60, best.source


def check(cfg, sc, pick, name: str, year: int | None, queue=None, display: str = "") -> Check:
    """Compare the picked main title with the film's runtime. May switch pick.titles to the
    title that has the film's length (only when DiscRip picked by itself), or flag the pick.
    "part1" / "part2": one disc of a film split over two discs (see the module doc)."""
    out = Check()
    if not pick.titles or pick.source == "override" or not name:
        return out
    out.runtime, out.source = runtime(cfg, name, year)
    if not out.runtime:
        return out
    main = pick.titles[0]
    film = out.runtime
    out.first = first_part(queue, display, main.duration, film, sc.label) if display and len(pick.titles) == 1 \
        else None
    if out.first is not None:                         # the second disc of a two-disc film
        out.verdict = "part2"
        out.note = f"part 2 of {name}"
        log.info("'%s' holds the rest of %s: part 2, joined with part 1 when both are encoded", sc.label, name)
        return out
    if main.duration >= film - max(TOO_SHORT_MIN, TOO_SHORT_RATIO * film):
        out.verdict = "ok"
        return out
    from discrip.lookup import fits
    from discrip.titlepick import LONG_EXTRA, SHORTER
    if pick.source in ("score", "ambiguous"):        # DiscRip's own pick: another title may be the film
        better = [c.title for c in pick.candidates
                  if c.skip in ("", SHORTER, LONG_EXTRA) and c.in_order is not False
                  and c.title.id != main.id and fits(film // 60, c.title.duration)]
        if better:
            best = min(better, key=lambda t: abs(t.duration - film))
            log.info("Title %d is %d min, but %s is %d min on %s: title %d (%d min) is the film", main.id,
                     main.duration // 60, name, film // 60, out.source, best.id, best.duration // 60)
            pick.titles = [best]
            pick.flagged = ""
            out.verdict = "switched"
            return out
    share = main.duration / film
    disc = label_disc(getattr(sc, "disc_label", sc.label)) or label_disc(sc.label) or (sc.db.disc_index if sc.db and sc.db.disc_count >= 2 else None)
    if len(pick.titles) == 1 and PART_RANGE[0] <= share <= PART_RANGE[1] \
            and (disc == 1 or HALF_RANGE[0] <= share <= HALF_RANGE[1]):
        out.verdict = "part1"
        out.note = (f"part 1 of {name}: {main.duration // 60} of its {film // 60} min (the rest is on the "
                    f"next disc)")
        log.info("'%s' holds %d of the %d minutes of %s: filed as part 1; the next disc of the film becomes "
                 "part 2, and the two are joined into one file when both are encoded",
                 sc.label, main.duration // 60, film // 60, name)
        return out
    out.verdict = "short"
    out.note = (f"the main title is {main.duration // 60} min but {name} runs {film // 60} min on "
                f"{out.source}: wrong cut or playlist? check it")
    log.warning("%s", out.note[0].upper() + out.note[1:])
    pick.flagged = f"{pick.flagged}; {out.note}" if pick.flagged else out.note
    return out


# --------------------------------------------------------------------------- two discs, one film

def part_path(dst: Path, n: int) -> Path:
    """'Gone with the Wind (1939).mkv' -> 'Gone with the Wind (1939) - part1.mkv' (Jellyfin/Plex stacking)."""
    dst = Path(dst)
    return dst.with_name(f"{dst.stem} - part{n}{dst.suffix}")


def first_part(queue, display: str, duration: int, film: int, label: str):
    """The queued part 1 that this disc continues: the same film ('Gone with the Wind (1939)'), and
    this disc either says it is disc 2 or holds about the rest of the film."""
    from discrip.naming import safe_name
    if queue is None:
        return None
    for j in queue.jobs:
        if j.part == 1 and j.whole and Path(j.whole).stem == safe_name(display) \
                and not any(o.whole == j.whole and o.part == 2 for o in queue.jobs):
            rest = film - (j.expected_duration or 0) if film else 0
            if label_disc(label) == 2 or (rest and abs(duration - rest) <= max(600, 0.15 * rest)):
                return j
    return None


def join_when_complete(queue, cfg, tools, job) -> Path | None:
    """After an encode: when every part of its film is encoded, join them into one file (mkvmerge
    appends them, nothing is re-encoded) and delete the parts. Until then (or if joining fails) the
    parts stay as part1/part2, which Jellyfin and Plex play as one film."""
    from discrip import proc, verify
    from discrip.jobqueue import DONE
    if not job.part or not job.whole:
        return None
    parts = sorted((j for j in queue.jobs if j.whole == job.whole and j.part), key=lambda j: j.part)
    if len(parts) < max(2, job.parts) or any(j.status != DONE or not Path(j.dst).is_file() for j in parts):
        return None
    whole = Path(job.whole)
    if whole.suffix.lower() != ".mkv" or getattr(tools, "mkvmerge", None) is None:
        log.info("%s: its parts stay part1/part2 (joining needs MKV files and MKVToolNix)", whole.stem)
        return None
    tmp = whole.with_name(whole.stem + ".joining.mkv")
    args = ["-o", tmp, parts[0].dst]
    for j in parts[1:]:
        args += ["+", j.dst]
    log.info("Joining %d parts into %s", len(parts), whole.name)
    try:
        r = proc.capture(tools.mkvmerge.cmd(*args), timeout=3 * 3600)
        if r.returncode >= 2 or not tmp.is_file():
            raise OSError((r.stdout or r.stderr or "mkvmerge failed").strip().splitlines()[-1])
        expected = sum(j.expected_duration or 0 for j in parts)
        probe = verify.probe(tmp, tools.mkvmerge, getattr(tools, "ffprobe", None))
        if expected and probe and probe.duration and abs(probe.duration - expected) > max(30, 0.01 * expected):
            raise OSError(f"the joined file is {probe.duration / 60:.0f} min, the parts {expected / 60:.0f}")
    except (OSError, ValueError) as exc:
        tmp.unlink(missing_ok=True)
        log.warning("Could not join the parts of %s (%s): they stay part1/part2, which Jellyfin plays as one",
                    whole.stem, exc)
        return None
    os.replace(tmp, whole)
    for j in parts:
        Path(j.dst).unlink(missing_ok=True)
    first = parts[0]
    queue.update(first, dst=str(whole), label=whole.stem, part=0, parts=0, whole="",
                 expected_duration=sum(j.expected_duration or 0 for j in parts))
    for j in parts[1:]:
        queue.remove(j)
    log.info("Joined: %s", whole)
    return whole
