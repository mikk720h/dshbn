"""The films on your server, as a list DiscRip only reads: it opens the folder to see the names in it and never
writes, moves or deletes anything there. An .mp4 is from a DVD, an .mkv from a Blu-ray. The list is kept on this
PC (server_films.json), so it is there while the server sleeps, and a disc you already have is told at once.
The list comes from Jellyfin itself when its login is in Settings (jellyfin.py), else from the folder."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

from discrip.logsetup import log

FILE = "server_films.json"
LIST = 4                         # raised when the list holds something new, so an old one is fetched again
FROM = {".mp4": "DVD", ".m4v": "DVD", ".mkv": "Blu-ray"}
FRESH = 3600.0                   # seconds the list is good for before the server is looked at again
LOOK = 20.0                      # seconds the look may take when a disc waits for it
_SKIP = {"extras", "featurettes", "behind the scenes", "deleted scenes", "trailers", "specials", "subs"}
_TMDB = re.compile(r"tmdb(?:id)?-(\d+)", re.I)
_EXTRA = re.compile(r"(^|[-._ ])(trailer|sample|featurette|behindthescenes|deleted|interview|scene|clip|extra|"
                    r"other|theme|backdrop)\d*$", re.I)
_lock = threading.Lock()


def films_in(folder: Path, stop=lambda: False) -> list[dict]:
    """Every film under a folder: [{"name", "year", "tmdb", "kinds": ["Blu-ray", "DVD"], "files"}], by name.
    Shows are left out. Only names are read. Raises OSError when the folder itself can't be opened."""
    from discrip.library import _name_year, episode_numbers
    found: dict[str, dict] = {}

    def add(title: str, files: list[str]) -> None:
        kinds = {FROM[Path(f).suffix.lower()] for f in files}
        name, year = _name_year(title)
        m = _TMDB.search(title)
        film = found.setdefault(m[1] if m else f"{name.casefold()}|{year}", {
            "name": name, "year": year, "tmdb": int(m[1]) if m else None, "kinds": [], "files": []})
        film["kinds"] = sorted(kinds | set(film["kinds"]))
        film["files"] += files

    def look(path: Path, depth: int) -> None:
        if stop():
            return
        with os.scandir(path) as it:
            entries = sorted(it, key=lambda e: e.name.lower())
        videos = [e.name for e in entries if Path(e.name).suffix.lower() in FROM and e.is_file()
                  and ".incomplete" not in e.name and not _EXTRA.search(Path(e.name).stem)]
        if any(episode_numbers(v) for v in videos):
            return                                           # a show's folder
        own = bool(_name_year(path.name)[1] or _TMDB.search(path.name))
        if depth and videos and (own or not all(_name_year(Path(v).stem)[1] for v in videos)):
            add(path.name if own or not _name_year(Path(videos[0]).stem)[1] else Path(videos[0]).stem, videos)
        elif videos:
            for v in videos:                                 # films lying loose, or a box in one folder
                add(Path(v).stem, [v])
        for e in entries:
            if depth < 2 and not e.name.startswith((".", "$", "@")) and e.name.lower() not in _SKIP and e.is_dir():
                try:
                    look(Path(e.path), depth + 1)
                except OSError as exc:
                    log.debug("couldn't look in %s: %s", e.path, exc)
    look(Path(folder), 0)
    return sorted(found.values(), key=lambda f: (f["name"].casefold(), f["year"] or 0))


def load(state_dir: Path) -> dict:
    """{"when", "folder", "films"} of the last look ({} when there is none)."""
    try:
        data = json.loads((Path(state_dir) / FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("films"), list) else {}
    except (OSError, ValueError):
        return {}


def source(cfg) -> str:
    """Where the list comes from: "Jellyfin (http://nas:8096, DiscRip)", the folder, or "" for nowhere."""
    from discrip import jellyfin
    if jellyfin.is_on(cfg):
        return f"Jellyfin ({jellyfin.address(cfg.jellyfin.address)}, {cfg.jellyfin.username})"
    return cfg.behavior.server_films


def refresh(cfg, stop=lambda: False, asked: bool = False) -> dict:
    """Look at the server now and keep the list. When it can't be reached, the last list stays, with "problem" saying
    why. `asked`: you pressed the button, so a login that was refused is tried again."""
    from discrip import jellyfin
    folder = source(cfg)
    if not folder:
        return {}
    with _lock:
        old = load(cfg.state_dir)
        try:
            films, shows = jellyfin.everything(cfg, stop, asked) if jellyfin.is_on(cfg) else \
                (films_in(Path(folder), stop), [])
        except (OSError, jellyfin.JellyfinError) as exc:
            log.info("The films on your server can't be looked at now (%s); using the last list", exc)
            problem = str(exc) if isinstance(exc, jellyfin.JellyfinError) else \
                "The folder can't be opened now. Is the server on?"
            return {**(old if old.get("folder") == folder else {}), "problem": problem}
        if stop():
            return old
        data = {"when": time.strftime("%Y-%m-%d %H:%M"), "at": time.time(), "folder": folder, "films": films,
                "shows": shows, "list": LIST}
        try:
            path = Path(cfg.state_dir) / FILE
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            log.debug("the server's film list wasn't kept: %s", exc)
    if jellyfin.is_on(cfg):
        from discrip import duplicates
        duplicates.update_notes(cfg.state_dir, data)
    log.info("Your server has %d films (%d from Blu-ray, %d from DVD) and %d shows", len(films),
             sum("Blu-ray" in f["kinds"] for f in films), sum("Blu-ray" not in f["kinds"] for f in films), len(shows))
    return data


def films(cfg, wait: float = LOOK) -> list[dict]:
    """The films on your server."""
    return _listed(cfg, wait).get("films", [])


def _listed(cfg, wait: float = LOOK) -> dict:
    """The list, looked up again when it is old; a server that takes longer than `wait` gives the last one."""
    folder = source(cfg)
    if not folder:
        return {}
    data = load(cfg.state_dir)
    if data.get("folder") != folder:
        data = {}
    if data.get("list") == LIST and (data["films"] or data.get("shows")) and 0 <= time.time() - data.get("at", 0) < FRESH:
        return data
    out: dict = {}
    t = threading.Thread(target=lambda: out.update(refresh(cfg)), name="server-films", daemon=True)
    t.start()
    t.join(wait)
    return out or data


def episodes(cfg, show: str, year: int | None, tmdb_id: int | None = None) -> dict[tuple[int, int], set[str]]:
    """{(season, episode): {"DVD", "Blu-ray"}} of a show in Jellyfin ({} when it isn't there)."""
    from discrip import jellyfin
    from discrip.series import same_show
    if not jellyfin.is_on(cfg):
        return {}
    every = _listed(cfg).get("shows", [])
    mine = [s for s in every if tmdb_id and s.get("tmdb") == tmdb_id] or [
        s for s in every if not (tmdb_id and s.get("tmdb")) and not (year and s.get("year") and s["year"] != year)
        and (same_show(s["name"], show) or same_show(s.get("original") or s["name"], show))]
    out: dict[tuple[int, int], set[str]] = {}
    for s in mine:
        for season, numbers in s["seasons"].items():
            for n, kinds in numbers.items():
                out.setdefault((int(season), int(n)), set()).update(kinds)
    return out


def worth_keeping(there: dict[tuple[int, int], set[str]], disc_kind: str | None) -> set[tuple[int, int]]:
    """Those a disc of this kind has nothing better than: a Blu-ray is better than an episode from DVD."""
    return {e for e, kinds in there.items() if disc_kind != "bluray" or "Blu-ray" in kinds}


def codes(numbers) -> str:
    """{(1, 1), (1, 2), (1, 3), (1, 5)} -> 'S01 E01-E03, E05'."""
    out = []
    for season in sorted({s for s, _ in numbers}):
        runs: list[list[int]] = []
        for n in sorted(n for s, n in numbers if s == season):
            if runs and n == runs[-1][1] + 1:
                runs[-1][1] = n
            else:
                runs.append([n, n])
        out.append(f"S{season:02d} " + ", ".join(f"E{a:02d}" + (f"-E{b:02d}" if b > a else "") for a, b in runs))
    return " and ".join(out)


def episodes_question(show: str, have: set[tuple[int, int]], there: dict, whole: bool, disc_kind: str | None) -> str:
    """What to ask before a disc with episodes you have is ripped. `whole`: you have all of its episodes."""
    kinds = set().union(*(there[e] for e in have))
    one = len(have) == 1
    better = all("Blu-ray" in there[e] for e in have)
    source = "on Blu-ray" if better else "from DVD" if kinds == {"DVD"} else "from DVD and Blu-ray"
    text = f"You already have {show} {codes(have)} {source}, in Jellyfin."
    if disc_kind == "dvd" and better:
        text += " This disc is the DVD, with a poorer picture."
    if whole:
        return f"{text} Rip {'it' if one else 'them'} again?"
    return f"{text} Rip only the rest of the disc?"


def find(films: list[dict], name: str, year: int | None, tmdb_id: int | None = None) -> dict | None:
    """This film in the list: by TMDB's number, else its name and year."""
    if tmdb_id:
        hit = next((f for f in films if f.get("tmdb") == tmdb_id), None)
        if hit:
            return hit
    from discrip.imdb import same_title
    return next((f for f in films if year and f.get("year") == year 
                 and (same_title(f["name"], name) or same_title(f.get("original") or f["name"], name))
                 and not (tmdb_id and f.get("tmdb"))), None)


def have(cfg, name: str, year: int | None, tmdb_id: int | None = None) -> tuple[list[str], str]:
    """(["Blu-ray", "DVD"], where) for a film you have already, on the server or in DiscRip's Movies folder;
    ([], "") when you don't."""
    kinds: set[str] = set()
    where = []
    hit = find(films(cfg), name, year, tmdb_id)
    if hit:
        kinds |= set(hit["kinds"])
        where.append("on your server")
    own = cfg.paths.output_dir
    if own and str(own).rstrip("\\/").lower() != source(cfg).rstrip("\\/").lower():
        try:
            hit = find(films_in(Path(own)), name, year, tmdb_id)
        except OSError:
            hit = None
        if hit:
            kinds |= set(hit["kinds"])
            where.append("in your Movies folder")
    return sorted(kinds), " and ".join(where)


def question(film: str, kinds: list[str], where: str, disc_kind: str | None) -> str:
    """What to ask before this disc is ripped ("" when it is worth ripping: a Blu-ray of a film you only have
    from DVD)."""
    if not kinds or (disc_kind == "bluray" and "Blu-ray" not in kinds):
        return ""
    best = "Blu-ray" if "Blu-ray" in kinds else "DVD"
    if disc_kind == "dvd" and best == "Blu-ray":
        return (f"You already have {film} on Blu-ray, {where}. This disc is the DVD, with a poorer picture. "
                "Rip it anyway?")
    return f"You already have {film} from {best}, {where}. Rip it again?"


def _dvd_files(cfg, name: str, year: int | None, tmdb: int | None, listed: list[dict] | None = None) -> dict:
    """{"in your Movies folder": ["Alien.mp4"], "on your server": [...]}: the DVD versions of a film. A place that
    can't be looked at now isn't in it; one without a DVD version has []."""
    out, own = {}, cfg.paths.output_dir
    places = []
    try:
        places.append(("in your Movies folder", films_in(Path(own))))
    except OSError:
        pass
    if source(cfg) and str(own).rstrip("\\/").lower() != source(cfg).rstrip("\\/").lower():
        places.append(("on your server", films(cfg) if listed is None else listed))
    for where, found in places:
        hit = find(found, name, year, tmdb) or {}
        out[where] = [f for f in hit.get("files", []) if FROM[Path(f).suffix.lower()] == "DVD"]
    return out


def remember_to_delete(cfg, target: Path, disc_kind: str) -> str:
    """A film just finished from Blu-ray that you also have from DVD: a note for you to delete the DVD version ("" when
    there is none). DiscRip deletes and moves nothing."""
    from discrip import notes
    from discrip.library import _name_year
    target = Path(target)
    if disc_kind != "bluray" or target.suffix.lower() != ".mkv":
        return ""
    m = _TMDB.search(target.parent.name)
    name, year = _name_year(target.parent.name)
    tmdb = int(m[1]) if m else None
    old = {where: files for where, files in _dvd_files(cfg, name, year, tmdb).items() if files}
    if not old:
        return ""
    text = (f"Remember to delete the DVD version of {name}" + (f" ({year})" if year else "") + ": "
            + " and ".join(f"{', '.join(files)} {where}" for where, files in old.items())
            + ". You have it from Blu-ray now.")
    notes.add(cfg.state_dir, text, film=[name, year, tmdb], where=list(old))
    return text


def tidy_notes(cfg) -> None:
    """Notes about DVD versions that are deleted by now go away by themselves."""
    from discrip import notes
    waiting = [n for n in notes.load(cfg.state_dir) if n.get("film")]
    if not waiting:
        return
    listed = films(cfg)
    for n in waiting:
        left = _dvd_files(cfg, *n["film"], listed)
        if all(left.get(where) == [] for where in n.get("where") or ["?"]):
            log.info("The DVD version of %s is gone: its note is too", n["film"][0])
            notes.remove(cfg.state_dir, n["text"])
