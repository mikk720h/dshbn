"""Bonus short films on a movie disc (Disney and Pixar discs: Paperman on Wreck-It Ralph, Feast on
Big Hero 6, a Pixar short on each Pixar film).

The short has nothing to do with the film, so it is ripped and filed as a film of its own:
Movies/Paperman (2012)/Paperman (2012).mkv. It is found in two ways:

1. TheDiscDB names it: a title it lists whose name TMDB knows as a short film of that length.
2. TheDiscDB doesn't know the disc: TMDB's short films from the same studio (Walt Disney Animation
   Studios, Pixar ...) released around the film's year, whose length fits a short title on the disc.

Nothing is asked. When several shorts fit the length (DC's Showcase shorts all run 14-16 minutes),
the one released closest to the film wins: a disc's short comes out with it.
Needs [tmdb] api_key. Turn it off with [behavior] find_short_films = false.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass

from discrip.logsetup import log
from discrip.progress import fmt_duration
from discrip.thediscdb import _urllib_fetch
from discrip.titlepick import SAME_FILM_OVERLAP, Film, duplicates, find_play_all, match_db_titles, segment_overlap

SHORT_MIN = 150          # 2.5 min: shorter titles are logos, trailers and menus
COLLECTION_MIN = 90      # on a disc of shorts only: Luxo Jr. runs 2 minutes
SHORT_MAX = 40 * 60      # the Academy's limit for a short film
LATE_DAYS = 60           # a short released this long after the film can't be on its disc
_NOT_A_SHORT = re.compile(r"\b(trailer|teaser|promo|sneak peek|making of|behind the scenes|featurette|"
                          r"deleted|outtake|blooper|gag reel|commentary|music video|sing.?along|recap)\b", re.I)


@dataclass
class Short:
    tmdb_id: int
    name: str
    year: int | None
    minutes: int | None
    days: int | None = None      # days from the film's release to the short's (negative: the short came first)
    one_studio: bool = False     # only one of the film's several studios made it: a weaker sign


def fits(seconds: int, minutes: int | None) -> bool:
    """A short's listed runtime (whole minutes, often rounded up) against the disc title."""
    if not minutes:
        return False
    return abs(seconds / 60 - minutes) <= max(1.5, minutes * 0.15)


def candidates(info, main, taken_ids: set[int], shortest: int = SHORT_MIN) -> list:
    """Short titles on the disc that could be a film of their own: 2.5-40 minutes (`shortest`), not
    part of the main film's video, no play-all, no duplicate."""
    shorts = [t for t in info.titles if shortest <= t.duration <= SHORT_MAX and t.id not in taken_ids]
    play_all = find_play_all(info.titles, min_part=shortest)
    dups = duplicates(shorts)
    out = []
    for t in shorts:
        if t.id in play_all or t.id in dups:
            continue
        overlap = segment_overlap(main, t) if main is not None else None
        if overlap is not None and overlap > SAME_FILM_OVERLAP:
            continue                       # a piece of the film itself (a chapter, a scene)
        out.append(t)
    return out


# --------------------------------------------------------------------------- TMDB

def _get(url: str, fetch: Callable, headers: dict) -> dict:
    return json.loads(fetch(url, None, headers, 10))


def _movie(api_key: str, name: str, year: int | None, fetch: Callable) -> dict | None:
    """The main film's TMDB record (with its studios)."""
    from discrip.series import TMDB_API, _tmdb_auth
    headers, kp = _tmdb_auth(api_key)
    q = urllib.parse.urlencode({**kp, "query": name, **({"year": year} if year else {})})
    results = _get(f"{TMDB_API}/search/movie?{q}", fetch, headers).get("results") or []
    if not results:
        return None
    p = urllib.parse.urlencode(kp)
    return _get(f"{TMDB_API}/movie/{results[0]['id']}" + (f"?{p}" if p else ""), fetch, headers)


def studio_shorts(api_key: str, name: str, year: int | None, fetch: Callable | None = None,
                  any_studio: bool = False) -> list[Short]:
    """Short films (40 min or less) from the film's studios, released the year before to the year
    after it. [] when unknown. Never raises."""
    from discrip.series import TMDB_API, _tmdb_auth
    if not api_key or not name:
        return []
    fetch = fetch or _urllib_fetch
    headers, kp = _tmdb_auth(api_key)
    try:
        film = _movie(api_key, name, year, fetch)
        if not film:
            return []
        year = year or int((film.get("release_date") or "0")[:4] or 0) or None
        companies = [str(c["id"]) for c in film.get("production_companies") or [] if c.get("id")]
        if not companies or not year:
            return []
        def discover(join: str) -> list[dict]:
            q = urllib.parse.urlencode({**kp, "with_companies": join.join(companies), "with_runtime.lte": 40,
                                        "primary_release_date.gte": f"{year - 1}-01-01",
                                        "primary_release_date.lte": f"{year + 1}-12-31",
                                        "sort_by": "popularity.desc", "language": "en-US"})
            return [r for r in _get(f"{TMDB_API}/discover/movie?{q}", fetch, headers).get("results") or []
                    if r.get("id") != film.get("id")]
        # every one of the film's studios ("Warner Bros. Animation" and "DC": DC's shorts, not Looney
        # Tunes); any of them when that finds nothing
        loose = any_studio and len(companies) > 1
        found = discover("|") if any_studio or len(companies) == 1 else discover(",")
        if not found and not any_studio and len(companies) > 1:
            found, loose = discover("|"), True
        out = []
        for r in found[:20]:
            if r.get("id") == film.get("id"):
                continue
            p = urllib.parse.urlencode(kp)
            detail = _get(f"{TMDB_API}/movie/{r['id']}" + (f"?{p}" if p else ""), fetch, headers)
            minutes = detail.get("runtime") or None
            if minutes and minutes > 40:
                continue
            y = (r.get("release_date") or "")[:4]
            out.append(Short(int(r["id"]), r.get("title") or "", int(y) if y.isdigit() else None, minutes,
                             _days(r.get("release_date"), film.get("release_date")), loose))
    except Exception as exc:  # noqa: BLE001 - optional, never fatal
        log.info("TMDB lookup of %s's studio shorts failed: %s", name, exc)
        return []
    log.info("TMDB: %d short film(s) from %s's studio around %s: %s", len(out), name, year,
             ", ".join(f"{s.name} ({s.minutes or '?'} min)" for s in out) or "none")
    return out


def _days(a: str | None, b: str | None) -> int | None:
    from datetime import date
    try:
        return (date.fromisoformat(a) - date.fromisoformat(b)).days
    except (TypeError, ValueError):
        return None


def named_short(api_key: str, name: str, seconds: int, fetch: Callable | None = None) -> Short | None:
    """TheDiscDB's name for a title, if TMDB knows it as a short film of that length."""
    from discrip import imdb
    from discrip.series import TMDB_API, _tmdb_auth
    clean = re.sub(r"\s*[(\[].*?[)\]]\s*", " ", name)
    clean = re.sub(r"^(?:(?:theatrical|animated|bonus)\s+)?short(?:\s+film)?\s*[:\-–]\s*", "", clean, flags=re.I)
    clean = clean.strip(" -:")
    if not api_key or not clean or _NOT_A_SHORT.search(clean):
        return None
    fetch = fetch or _urllib_fetch
    headers, kp = _tmdb_auth(api_key)
    try:
        q = urllib.parse.urlencode({**kp, "query": clean})
        results = _get(f"{TMDB_API}/search/movie?{q}", fetch, headers).get("results") or []
        want = imdb.key(clean)
        for r in results[:5]:
            if want not in imdb.keys(r.get("title") or "") + imdb.keys(r.get("original_title") or ""):
                continue
            p = urllib.parse.urlencode(kp)
            detail = _get(f"{TMDB_API}/movie/{r['id']}" + (f"?{p}" if p else ""), fetch, headers)
            minutes = detail.get("runtime") or None
            if minutes and minutes <= 40 and fits(seconds, minutes):
                y = (r.get("release_date") or "")[:4]
                return Short(int(r["id"]), r.get("title") or clean, int(y) if y.isdigit() else None, minutes)
    except Exception as exc:  # noqa: BLE001
        log.info("TMDB lookup of %r failed: %s", clean, exc)
    return None


# --------------------------------------------------------------------------- the disc

def find(cfg, sc, main, name: str, year: int | None, taken_ids: set[int],
         fetch: Callable | None = None) -> list[tuple[object, Short, list[Short]]]:
    """[(title, best short, every short that fits)] for the short films on a movie disc. One short
    in the list = a clear match; several = shorts of about the same length (you pick)."""
    if not cfg.behavior.find_short_films or not cfg.tmdb.api_key:
        return []
    titles = candidates(sc.info, main, taken_ids)
    if not titles:
        return []
    out = []
    used: set[int] = set()
    rest = []
    mapping = match_db_titles(sc.info, sc.db) if sc.db else {}
    for t in titles:                                   # 1. TheDiscDB names the title
        dt = mapping.get(t.id)
        hit = named_short(cfg.tmdb.api_key, dt.item_title, t.duration, fetch) if dt and dt.item_title else None
        if hit and hit.tmdb_id not in used:
            used.add(hit.tmdb_id)
            out.append((t, hit, [hit]))
        elif not dt:
            rest.append(t)                             # TheDiscDB says nothing about it
    if not rest:
        return out
    for any_studio in (False, True):                   # 2. the studio's shorts, by length
        shorts = [s for s in studio_shorts(cfg.tmdb.api_key, name, year, fetch, any_studio) if s.tmdb_id not in used]
        out += _by_length(rest, shorts, used, main)
        rest = [t for t in rest if t.id not in {o[0].id for o in out}]
        if not rest:
            break
    return out


def _ranked(t, shorts: list[Short], used: set[int]) -> list[Short]:
    """The shorts a title may be, best first: of those whose length fits (within a minute of the
    closest: TMDB lists whole minutes), the one released closest to the film (a disc's short comes
    out with it: Superman: Red Son 2020-02-24, The Phantom Stranger 2020-02-25), then the closest
    length. Never one released after the disc came out."""
    fit = [s for s in shorts if s.tmdb_id not in used and fits(t.duration, s.minutes)
           and (s.days is None or s.days <= LATE_DAYS)]
    if not fit:
        return []
    off = {s.tmdb_id: abs(t.duration / 60 - s.minutes) for s in fit}
    best = min(off.values())
    return sorted((s for s in fit if off[s.tmdb_id] - best < 1.0),
                  key=lambda s: (abs(s.days) if s.days is not None else 10**6, off[s.tmdb_id]))


def _lesser_sound(t, main) -> bool:
    """Stereo on a disc whose film has surround sound: more likely a making-of than a cinema short."""
    from discrip.tracks import _channels
    n = [max((_channels(s) for s in x.streams if s.type == "audio"), default=0) if x else 0 for x in (t, main)]
    return 0 < n[0] <= 2 and n[1] >= 6


def _by_length(titles: list, shorts: list[Short], used: set[int], main=None) -> list:
    """Several short titles on one disc (a collection of DC Showcase shorts): the title whose
    length fits a short most closely is matched first, so a 14-minute title can't take the
    15-minute short from the 15-minute title. A short from only one of the film's studios needs more than its
    length: a title with lesser sound than the film (`main`) isn't one."""
    exact = [s for s in shorts if not s.one_studio]
    out, left = [], list(titles)
    while left:
        options = [(abs(t.duration / 60 - r[0].minutes), t, r) for t in left if 
                   (r := _ranked(t, exact if _lesser_sound(t, main) else shorts, used))]
        if not options:
            break
        _, t, ranked = min(options, key=lambda o: o[0])
        used.add(ranked[0].tmdb_id)
        out.append((t, ranked[0], ranked))
        left.remove(t)
    return sorted(out, key=lambda o: o[0].id)


def short_films(cfg, ui, sc, pick, name: str, year: int | None, taken_ids: set[int],
                fetch: Callable | None = None) -> list[Film]:
    """The short films to rip as films of their own (picked by themselves; see the module doc)."""
    main = pick.titles[0] if pick.titles else None
    films = []
    for t, s, fitting in find(cfg, sc, main, name, year, taken_ids, fetch):
        label = f"{s.name} ({s.year})" if s.year else s.name
        if len(fitting) > 1:
            log.info("Title %d (%s) fits %d short films; %s was released closest to %s%s", t.id,
                     fmt_duration(t.duration), len(fitting), label, name,
                     f" ({abs(s.days)} days apart)" if s.days is not None else "")
        log.info("Title %d (%s, %s) is the short film %s: ripped as its own film", t.id, t.source_file,
                 fmt_duration(t.duration), label)
        films.append(Film(t, s.name, s.year, tmdb_id=s.tmdb_id or None))
    return films


# --------------------------------------------------------------------------- a disc of only shorts

_COLLECTION_WORDS = re.compile(r"\b(?:short\s*films?|shorts|cartoons?|collection|anthology|volume|vol)\b", re.I)


@dataclass
class Collection:
    name: str                  # "Pixar Short Films Collection: Volume 1"
    year: int | None
    films: list                # [Film] one per short on the disc


def looks_like_collection(name: str) -> bool:
    """'Pixar Short Films Collection Volume 1', 'DC Showcase Original Shorts Collection'."""
    return bool(_COLLECTION_WORDS.search(name or ""))


def _record(api_key: str, name: str, fetch: Callable) -> dict | None:
    """The collection disc's own TMDB record (its studios and release date)."""
    return _movie(api_key, name, None, fetch)


def catalog(api_key: str, name: str, fetch: Callable | None = None) -> tuple[dict | None, list[Short]]:
    """(the collection's TMDB record, the shorts that may be on it): short films of the
    collection's studios, plus the films TMDB finds for its name without the collection words
    ('DC Showcase' for 'DC Showcase Original Shorts Collection'), all released before it.
    Oldest first. Never raises."""
    from discrip.series import TMDB_API, _tmdb_auth
    fetch = fetch or _urllib_fetch
    headers, kp = _tmdb_auth(api_key)
    try:
        record = _record(api_key, name, fetch)
        until = (record or {}).get("release_date") or ""
        found: dict[int, dict] = {}
        companies = [str(c["id"]) for c in (record or {}).get("production_companies") or [] if c.get("id")]
        if companies:
            for page in range(1, 6):                          # up to 100 shorts of the studio
                q = urllib.parse.urlencode({**kp, "with_companies": "|".join(companies), "with_runtime.gte": 1,
                                            "with_runtime.lte": 40, "sort_by": "primary_release_date.asc",
                                            "page": page, "language": "en-US",
                                            **({"primary_release_date.lte": until} if until else {})})
                data = _get(f"{TMDB_API}/discover/movie?{q}", fetch, headers)
                for r in data.get("results") or []:
                    found.setdefault(r["id"], r)
                if page >= (data.get("total_pages") or 1):
                    break
        words = _COLLECTION_WORDS.sub(" ", re.sub(r"[:\-–]", " ", name))
        words = re.sub(r"\b(?:original|the|complete|\d+)\b", " ", words, flags=re.I)
        words = re.sub(r"\s+", " ", words).strip()
        if words:
            q = urllib.parse.urlencode({**kp, "query": words})
            for r in (_get(f"{TMDB_API}/search/movie?{q}", fetch, headers).get("results") or [])[:20]:
                found.setdefault(r["id"], r)
        out = []
        for r in found.values():
            if record and r["id"] == record.get("id"):
                continue
            date = r.get("release_date") or ""
            days = _days(date, until) if until else None
            if days is not None and days > LATE_DAYS:
                continue                                      # came out after the collection
            p = urllib.parse.urlencode(kp)
            minutes = _get(f"{TMDB_API}/movie/{r['id']}" + (f"?{p}" if p else ""), fetch, headers).get("runtime")
            if not minutes or minutes > 40:
                continue
            out.append(Short(int(r["id"]), r.get("title") or "", int(date[:4]) if date[:4].isdigit() else None,
                             minutes, days))
    except Exception as exc:  # noqa: BLE001 - optional, never fatal
        log.info("TMDB lookup of the collection %r failed: %s", name, exc)
        return None, []
    out.sort(key=lambda s: (s.days if s.days is not None else 0, s.name))
    log.info("TMDB: %d short film(s) that may be on %s", len(out), name)
    return record, out


def series_of_shorts(cfg, sc, fetch: Callable | None = None) -> list[Short]:
    """'Wallace & Gromit': a disc whose name is one of TMDB's film collections, and whose titles are as long as the
    short films in it. The shorts, or [] when most of the disc's titles aren't among them. Never raises."""
    from discrip.imdb import key as plain
    from discrip.naming import clean_label
    from discrip.series import TMDB_API, _tmdb_auth
    name = clean_label(sc.label)
    titles = candidates(sc.info, None, set(), COLLECTION_MIN)
    if not cfg.behavior.find_short_films or not cfg.tmdb.api_key or not name or len(titles) < 2 \
            or any(t.duration > SHORT_MAX and t.id not in find_play_all(sc.info.titles, min_part=COLLECTION_MIN)
                   for t in sc.info.titles):
        return []
    fetch = fetch or _urllib_fetch
    headers, kp = _tmdb_auth(cfg.tmdb.api_key)
    try:
        q = urllib.parse.urlencode({**kp, "query": name})
        hit = next((r for r in _get(f"{TMDB_API}/search/collection?{q}", fetch, headers).get("results") or []
                    if plain(re.sub(r"(?i)\bcollection\b", "", r.get("name") or "").replace("&", "and"))
                    == plain(name.replace("&", "and"))), None)
        if hit is None:
            return []
        p = urllib.parse.urlencode(kp)
        tail = f"?{p}" if p else ""
        out = []
        for r in _get(f"{TMDB_API}/collection/{hit['id']}{tail}", fetch, headers).get("parts") or []:
            minutes = _get(f"{TMDB_API}/movie/{r['id']}{tail}", fetch, headers).get("runtime")
            date = r.get("release_date") or ""
            if minutes and minutes <= 40:
                out.append((date or "9", Short(int(r["id"]), r.get("title") or "",
                                               int(date[:4]) if date[:4].isdigit() else None, minutes)))
    except Exception as exc:  # noqa: BLE001 - optional, never fatal
        log.info("TMDB lookup of the short films %r failed: %s", name, exc)
        return []
    shorts_ = [s for _, s in sorted(out, key=lambda x: x[0])]
    found = align(titles, shorts_)
    return shorts_ if len(found) >= 2 and len(found) >= 0.6 * len(titles) else []


def _disc_order(t) -> tuple:
    m = re.search(r"(\d+)", t.source_file or "")
    return (int(m.group(1)) if m else 10**9, t.id)


def align(titles: list, shorts: list[Short]) -> dict[int, Short]:
    """{title id: short}: the disc's titles in disc order lined up with the shorts in release order
    (collections are mostly chronological), each title on a short whose length fits. The line-up
    matching the most titles, with the smallest length differences, wins: a 2-minute test film of the
    same studio can't break it. A title that doesn't fit the line-up (a documentary) stays unnamed:
    by length alone it would get some other film's name."""
    titles = sorted(titles, key=_disc_order)
    n, m = len(titles), len(shorts)
    NONE = (-1, 0.0)
    best = [[NONE] * (m + 1) for _ in range(n + 1)]       # (matched, -total minutes off)
    for i in range(n + 1):
        for j in range(m + 1):
            if i == 0 or j == 0:
                best[i][j] = (0, 0.0)
                continue
            options = [best[i - 1][j], best[i][j - 1]]
            t, s = titles[i - 1], shorts[j - 1]
            if fits(t.duration, s.minutes):
                k, off = best[i - 1][j - 1]
                options.append((k + 1, off - abs(t.duration / 60 - s.minutes)))
            best[i][j] = max(options)
    out: dict[int, Short] = {}
    i, j = n, m
    while i and j:
        t, s = titles[i - 1], shorts[j - 1]
        k, off = best[i - 1][j - 1]
        if fits(t.duration, s.minutes) and best[i][j] == (k + 1, off - abs(t.duration / 60 - s.minutes)):
            out[t.id] = s
            i, j = i - 1, j - 1
        elif best[i][j] == best[i - 1][j]:
            i -= 1
        else:
            j -= 1
    return out


def collection(cfg, sc, force: bool = False, fetch: Callable | None = None,
               known: list[Short] | None = None) -> Collection | None:
    """A disc of short films only (Pixar Short Films Collection, DC Showcase Original Shorts
    Collection): every short becomes a film of its own, gathered in a folder named after the
    collection. Only for a disc whose name says it is a collection (or force: no title on the disc
    is film-length). None when it isn't one."""
    from discrip.naming import clean_label
    if not cfg.behavior.find_short_films or not cfg.tmdb.api_key:
        return None
    name = sc.db.media_title if sc.db and sc.db.media_title else clean_label(sc.label)
    if not name or not (force or looks_like_collection(name) or known):
        return None
    titles = candidates(sc.info, None, set(), COLLECTION_MIN)
    if len(titles) < 2:
        return None
    record, shorts_ = ({"title": name}, known) if known else catalog(cfg.tmdb.api_key, name, fetch)
    mapping = match_db_titles(sc.info, sc.db) if sc.db else {}
    named = {}
    for t in titles:                                       # TheDiscDB's names first
        dt = mapping.get(t.id)
        hit = named_short(cfg.tmdb.api_key, dt.item_title, t.duration, fetch) if dt and dt.item_title else None
        if hit:
            named[t.id] = hit
    used = {s.tmdb_id for s in named.values()}
    named.update(align([t for t in titles if t.id not in named], [s for s in shorts_ if s.tmdb_id not in used]))
    if len(named) < 2 and not force:
        return None                                        # not a disc of these shorts after all
    title = (record or {}).get("title") or name
    date = (record or {}).get("release_date") or ""
    year = int(date[:4]) if date[:4].isdigit() else None
    films = []
    for n, t in enumerate(sorted(titles, key=_disc_order), 1):
        s = named.get(t.id)
        if s:
            films.append(Film(t, s.name, s.year, tmdb_id=s.tmdb_id or None))
        else:
            films.append(Film(t, flag=f"short {n} of {title} has no name yet: give it its name (Rename...)"))
    log.info("'%s' is a collection of short films (%s): %s", sc.label, title,
             "; ".join(f"title {f.title.id} = {f.name or '?'}" for f in films))
    return Collection(title, year, films)
