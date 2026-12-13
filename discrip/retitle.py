"""Rename episodes already in the TV folder to [series] naming, with IMDb's titles.

`discrip retitle` shows what would change; `discrip retitle --apply` renames. The
show comes from the folder (<series_dir>/<Show>/, or <Show>/Season NN/), the season and episode number
from the file name in any style ("S01E03", "S1.E3", "S01E01-E02"). The title is IMDb's when IMDb has one
([series] episode_titles = "imdb" or "imdb-english"), otherwise the one already in the file name stays.

Every rename is written to <state dir>/retitle-<time>.tsv (old and new path), so it can be
undone; files next to an episode with the same name (subtitles, .nfo, thumbnails) move with it.
"""

from __future__ import annotations

import csv
import re
import time
from dataclasses import dataclass
from pathlib import Path

from discrip.logsetup import log
from discrip.naming import safe_name

VIDEO = {".mkv", ".mp4", ".m4v", ".avi"}
_NUMBER = re.compile(r"S(\d{1,3})\s*\.?\s*E(\d{1,4})(?:\s*-\s*E?(\d{1,4}))?", re.I)
_SEASON_DIR = re.compile(r"^Season\s*(\d+)$", re.I)
_LEAD = re.compile(r"^[\s\-∙·•|]+")


@dataclass
class Rename:
    old: Path
    new: Path
    title: str                # the title the new name uses
    source: str               # "IMDb" | "kept" (the title already in the name)


def parse(name: str) -> tuple[int, int, int | None, str] | None:
    """(season, episode, last episode or None, title) from an episode's file name (no extension)."""
    m = _NUMBER.search(name)
    if not m:
        return None
    last = int(m.group(3)) if m.group(3) else None
    return int(m.group(1)), int(m.group(2)), last, _LEAD.sub("", name[m.end():]).strip()


def plan(cfg, series_dir: Path | None = None, show_filter: str = "") -> list[Rename]:
    from discrip import imdb, series
    root = Path(series_dir or cfg.paths.series_dir)
    use_imdb = cfg.series.episode_titles.startswith("imdb") and cfg.imdb.enabled
    out: list[Rename] = []
    for show_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        show = series.show_name(show_dir.name)
        if show_filter and show_filter.lower() not in show.lower():
            continue
        folders = [show_dir] + [p for p in sorted(show_dir.iterdir()) if p.is_dir() and _SEASON_DIR.match(p.name)]
        cache: dict[int, dict] = {}

        def titles_for(season: int) -> dict:
            if season not in cache:
                cache[season] = {}
                if use_imdb:
                    _, cache[season] = imdb.episode_titles(cfg.cache_dir, show, season,
                                                           style=imdb.style_for(cfg.series.episode_titles))
                    if not cache[season]:
                        log.info("IMDb has no episode titles for %s season %d: their titles stay", show, season)
            return cache[season]
        for folder in folders:                  # the show's own folder (every season in one) and any Season NN/
            for f in sorted(folder.iterdir()):  # not Extras/ (a folder, never a video file here)
                if not f.is_file() or f.suffix.lower() not in VIDEO:
                    continue
                parsed = parse(f.stem)
                if parsed is None:
                    log.info("Not an episode name, left alone: %s", f.name)
                    continue
                season, episode, last, old_title = parsed
                titles = titles_for(season)
                numbers = list(range(episode, (last or episode) + 1))
                found = [titles.get(n, "") for n in numbers]
                if titles and all(found):
                    title, source = " & ".join(found), "IMDb"
                else:
                    title, source = old_title, "kept"
                name = series.episode_name(cfg.series.naming, show, season, episode, title, last)
                new = f.with_name(f"{safe_name(name)}{f.suffix}")
                if new.name != f.name:
                    out.append(Rename(f, new, title, source))
    return out


def _companions(f: Path) -> list[Path]:
    """Files next to an episode that belong to it: 'name.da.srt', 'name.nfo', 'name-thumb.jpg'."""
    return [p for p in f.parent.iterdir()
            if p != f and p.is_file() and (p.name.startswith(f.stem + ".") or p.name.startswith(f.stem + "-"))]


def apply(cfg, renames: list[Rename], queue=None) -> tuple[int, Path | None]:
    """Rename (with companions), write the undo list, point finished queue entries at the new names.
    Returns (how many episodes, the undo list)."""
    if not renames:
        return 0, None
    clash = [r for r in renames if r.new.exists() and r.new.resolve() != r.old.resolve()]
    if clash:
        raise FileExistsError("these names are taken already: " + ", ".join(r.new.name for r in clash))
    undo = Path(cfg.state_dir) / f"retitle-{time.strftime('%Y%m%d-%H%M%S')}.tsv"
    undo.parent.mkdir(parents=True, exist_ok=True)
    done = 0
    moved: dict[str, str] = {}
    with undo.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["old", "new"])
        for r in renames:
            pairs = [(r.old, r.new)] + [(c, r.new.with_name(r.new.stem + c.name[len(r.old.stem):]))
                                         for c in _companions(r.old)]
            for old, new in pairs:
                old.rename(new)
                w.writerow([str(old), str(new)])
                fh.flush()                                   # written as it goes: a crash can still be undone
                moved[str(old)] = str(new)
            done += 1
            log.info("Renamed: %s -> %s", r.old.name, r.new.name)
    if queue is not None:
        for j in list(queue.jobs):
            if j.dst in moved:
                queue.update(j, dst=moved[j.dst])
    return done, undo


def undo(path: Path) -> int:
    """Put the names of one retitle run back."""
    rows = list(csv.reader(Path(path).open(encoding="utf-8"), delimiter="\t"))[1:]
    n = 0
    for old, new in reversed(rows):
        if Path(new).exists() and not Path(old).exists():
            Path(new).rename(old)
            n += 1
    return n
