"""Looking the library over without touching it: films you have twice, an episode much smaller than the rest of
its season, which disc a file came from, and whether the library answers before a disc is ripped."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from statistics import median

from discrip.logsetup import log

ODD_SIZE = 0.4               # smaller than this share of the season's middle size
ODD_LENGTH = 0.6             # shorter than this share of the season's middle length
FEWEST = 4                   # episodes to compare with
_TMDB = re.compile(r"tmdb(?:id)?-(\d+)", re.I)


def film_key(item) -> str:
    """What makes two folders the same film: TMDB's number, else the name and year ("" when there's no year:
    two films can share a name)."""
    m = _TMDB.search(Path(item.folder).name)
    return m[1] if m else f"{item.name.casefold()}|{item.year}" if item.year else ""


def duplicates(items) -> dict[Path, list]:
    """{a film's folder: the other folders with the same film}."""
    groups: dict[str, list] = {}
    numbers: dict[str, str] = {}
    films = [i for i in items if i.kind == "movie"]
    for i in films:                              # one folder with TMDB's number, the other without
        m = _TMDB.search(Path(i.folder).name)
        if m and i.year:
            numbers.setdefault(f"{i.name.casefold()}|{i.year}", m[1])
    for i in films:
        key = film_key(i)
        if key:
            groups.setdefault(numbers.get(key, key), []).append(i)
    return {i.folder: [o for o in g if o is not i] for g in groups.values() if len(g) > 1 for i in g}


def odd_sizes(item) -> list[Path]:
    """Files much smaller than the season's others (a cut-off episode); a file with two episodes counts half.
    A season half from DVD and half from Blu-ray isn't odd."""
    from discrip.library import episode_numbers
    seasons: dict[int, list[tuple[Path, float]]] = {}
    for f in item.files:
        found = episode_numbers(f.name)
        if found and found[0]:
            try:
                seasons.setdefault(found[0], []).append((f, f.stat().st_size / len(found[1])))
            except OSError:
                pass
    out = []
    for files in seasons.values():
        if len(files) < FEWEST:
            continue
        small = [f for f, size in files if size < ODD_SIZE * median(s for _, s in files)]
        if len(small) <= len(files) / 4:
            out += small
    return out


def season_lengths(jobs) -> dict[tuple, float]:
    """{season: the middle length of its episodes in the queue}, for the seasons with enough of them."""
    from discrip.gui.seasonrows import season_of
    found: dict[tuple, list[int]] = {}
    for j in jobs:
        key = season_of(j) if j.expected_duration else None
        if key:
            found.setdefault(key, []).append(j.expected_duration)
    return {key: median(v) for key, v in found.items() if len(v) >= FEWEST}


def odd_length(job, usual: float | None) -> str:
    """Why this encode is odd beside its season's others (`usual`: their middle length)."""
    if not usual or not job.expected_duration:
        return ""
    if job.expected_duration >= ODD_LENGTH * usual:
        return ""
    return (f"much shorter than the season's other episodes ({job.expected_duration // 60} min, the others about "
            f"{usual / 60:.0f})")


# --------------------------------------------------------------------------- which disc a file came from

FILE_DISCS = "file_discs.json"


def remember_disc(state_dir: Path, path: Path, label: str, when: str) -> None:
    """A finished file and its disc, by the file's name (its folder may move)."""
    if not label:
        return
    store = Path(state_dir) / FILE_DISCS
    data = _read(store)
    data[Path(path).name] = [label, when]
    try:
        store.parent.mkdir(parents=True, exist_ok=True)
        tmp = store.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=0, ensure_ascii=False), encoding="utf-8")
        tmp.replace(store)
    except OSError as exc:
        log.debug("couldn't note which disc %s came from: %s", path, exc)


def _read(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def disc_label(state_dir: Path, disc_key: str) -> str:
    """The label of a disc DiscRip knows, by its key."""
    label = str((_read(Path(state_dir) / "known_discs.json").get(disc_key) or {}).get("label") or "") if disc_key else ""
    if label or not disc_key:
        return label
    from discrip.series import SessionStore
    return next((s.discs[disc_key].get("label", "") for s in SessionStore(state_dir).all() if disc_key in s.discs), "")


def which_disc(state_dir: Path, path: Path, jobs=(), show: str = "") -> tuple[str, str] | None:
    """(the disc's label, when it was ripped) of a library file; None when DiscRip doesn't know."""
    path = Path(path)
    hit = _read(Path(state_dir) / FILE_DISCS).get(path.name)
    if hit:
        return str(hit[0]), str(hit[1])
    for j in jobs:
        if Path(j.dst).name == path.name and j.disc_key:
            label = disc_label(state_dir, j.disc_key)
            if label:
                return label, j.finished or j.created
    from discrip.library import episode_numbers
    from discrip.series import SessionStore
    found = episode_numbers(path.name)
    for s in SessionStore(state_dir).all() if found and show else ():
        if s.show.casefold() == show.casefold() and s.season == found[0]:
            for d in s.discs.values():
                if found[1][0] in (d.get("episodes") or []) and d.get("label"):
                    return d["label"], d.get("when", "")
    return None


# --------------------------------------------------------------------------- is the library there

def answers(folder: Path | None, seconds: float = 12.0) -> bool:
    """The folder, or the drive it will be made on, can be looked into within `seconds`."""
    if folder is None:
        return True
    ok = []

    def look():
        import os
        for p in (Path(folder), *Path(folder).parents):
            try:
                with os.scandir(p) as it:
                    next(it, None)
                ok.append(True)
                return
            except FileNotFoundError:
                continue                     # not made yet: is the folder above it there?
            except OSError:
                return
    t = threading.Thread(target=look, name="library-answers", daemon=True)
    t.start()
    t.join(seconds)
    return bool(ok)


def silent_folders(cfg) -> list[Path]:
    """The library folders that don't answer now."""
    folders = dict.fromkeys(p for p in (cfg.paths.output_dir, cfg.paths.series_dir) if p)
    return [p for p in folders if not answers(p)]
