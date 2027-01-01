"""Film box sets. Rip the first film of a box (Alien) and DiscRip remembers which films belong with it (TMDB's
"Alien Collection") and how long they are. The next disc's name often says nothing (DISC_2, DVD_VIDEO): when the
length fits just one film of the box that you haven't ripped yet, that is the film.

Kept for a day in film_box.json. Films that are sold together but don't belong together on TMDB aren't known."""

from __future__ import annotations

import json
import re
import time
import urllib.parse
from concurrent.futures.thread import ThreadPoolExecutor        # not from concurrent.futures: see sublang._ocr
from pathlib import Path

from discrip import imdb
from discrip.logsetup import log

BOX_FILE = "film_box.json"
KEEP_SECONDS = 24 * 3600
MOST_FILMS = 40
# words in a disc's name that don't say which film it is
SAYS_NOTHING = {"dvd", "video", "dvdvideo", "disc", "disk", "d", "cd", "bd", "bluray", "blu", "ray", "logical", "volume",
                "id", "vol", "movie", "film", "feature", "main", "cdrom", "bdrom", "rom", "untitled", "new", "no",
                "name", "side", "a", "b", "pal", "ntsc", "eu", "uk", "us", "dk", "scn", "nordic", "ww", "box", "set"}
_COMMON = SAYS_NOTHING | {"the", "and", "of", "collection", "part", "in", "for", "to"}


def _path(cfg) -> Path:
    return Path(cfg.state_dir) / BOX_FILE


def load(cfg) -> dict:
    """{"id", "name", "films": [{"id", "name", "year", "minutes", "poster_path"}], "discs": {disc key: {"film",
    "label"}}, "when"}; {} when no box is being ripped (or the last disc of it was over a day ago)."""
    try:
        box = json.loads(_path(cfg).read_text(encoding="utf-8"))
        return box if 0 <= time.time() - box["when"] < KEEP_SECONDS and box["films"] and box["discs"] else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _save(cfg, box: dict) -> None:
    path = _path(cfg)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(box, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        log.warning("Couldn't remember the film box: %s", exc)


def _collection(cfg, collection_id: int, fetch=None) -> list[dict]:
    """The films of a TMDB collection that are out, each with its length."""
    from discrip import lookup, series
    from discrip.thediscdb import _urllib_fetch
    headers, key_param = series._tmdb_auth(cfg.tmdb.api_key)
    q = urllib.parse.urlencode({**key_param, "language": "en-US"})
    data = json.loads((fetch or _urllib_fetch)(f"{series.TMDB_API}/collection/{collection_id}?{q}", None, headers, 10))
    films = []
    for p in (data.get("parts") or [])[:MOST_FILMS]:
        year = (p.get("release_date") or "")[:4]
        if year.isdigit() and int(year) <= time.localtime().tm_year:
            films.append({"id": int(p["id"]), "year": int(year), "poster_path": p.get("poster_path") or "",
                          "name": series.result_name(cfg.tmdb.api_key, "movie", p, lookup._langs(cfg), fetch)})
    with ThreadPoolExecutor(8) as pool:
        for f, minutes in zip(films, pool.map(lambda f: lookup.tmdb_minutes(cfg.tmdb.api_key, f["id"], fetch), films)):
            f["minutes"] = minutes
    return films


def remember(cfg, tmdb_id: int | None, disc_key: str, label: str, fetch=None) -> dict:
    """This disc is the film `tmdb_id`: the box it belongs to is the one being ripped now. Called again for a
    disc whose film was wrong. Returns the box ({} when the film is in none). Never raises."""
    from discrip import lookup
    if not cfg.tmdb.api_key or not tmdb_id:
        return {}
    box = load(cfg)
    try:
        if not any(f["id"] == tmdb_id for f in box.get("films", [])):
            if box.get("discs", {}).pop(disc_key, None):        # it was taken for a film of that box, and isn't
                _save(cfg, box)
            coll = lookup._tmdb_film(cfg.tmdb.api_key, tmdb_id, fetch).get("belongs_to_collection") or {}
            if not coll.get("id"):
                return {}
            films = _collection(cfg, int(coll["id"]), fetch)
            if len(films) < 2:
                return {}
            box = {"id": coll["id"], "name": coll.get("name") or "box", "films": films, "discs": {}}
            log.info("Part of the %s: if the other films are next, DiscRip knows them by their length", box["name"])
        box["discs"][disc_key] = {"film": tmdb_id, "label": label}
        box["when"] = time.time()
        _save(cfg, box)
        return box
    except Exception as exc:  # noqa: BLE001 - optional, never stops a rip
        log.info("The film's box couldn't be looked up: %s", exc)
        return {}


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[\W_\d]+", (text or "").lower()) if w]


def belongs(label: str, box: dict) -> bool:
    """Could a disc of this name be from the box? Yes when its name says nothing, or shares a word with the
    box, its films or the discs before it, or has the box's initials."""
    words = _words(label)
    if all(w in SAYS_NOTHING for w in words):
        return True
    known = " ".join([box["name"], *(f["name"] for f in box["films"]), *(d["label"] for d in box["discs"].values())])
    if {w for w in words if len(w) > 2} & (set(_words(known)) - _COMMON):
        return True
    initials = "".join(w[0] for w in _words(box["name"]) if w != "collection")
    return len(initials) >= 3 and words[0] == initials


def left(box: dict, disc_key: str) -> list[dict]:
    """The films of the box that no other disc was."""
    used = {d["film"] for k, d in box.get("discs", {}).items() if k != disc_key}
    return [f for f in box.get("films", []) if f["id"] not in used]


def fitting(box: dict, disc_key: str, duration: int | None) -> list[dict]:
    from discrip.lookup import _fits_close
    return [f for f in left(box, disc_key) if duration and _fits_close(f["minutes"], duration)]


def find(cfg, label: str, duration: int | None, disc_key: str, found=None) -> tuple[dict | None, list[dict], str]:
    """(the film of the box this disc is, every film of it that has this length, the box's name). The film is
    None unless there is no doubt between two of them. `found`: DiscRip's own unsure answer, if any."""
    box = load(cfg)
    if not box:
        return None, [], ""
    fit = fitting(box, disc_key, duration)
    if found is not None:
        mine = next((f for f in left(box, disc_key) if imdb.key(f["name"]) == imdb.key(found.name)
                     and f["year"] == found.year), None)
        return (mine if mine and (mine in fit or not mine["minutes"]) else None), fit, box["name"]
    return (fit[0] if len(fit) == 1 and belongs(label, box) else None), fit, box["name"]
