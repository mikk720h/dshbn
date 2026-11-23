"""The film's real name and year (and movie or TV) when TheDiscDB doesn't know the disc:
TMDB first, IMDb's data files when TMDB has no answer.

Only an exact name match counts ('Alien', not 'Aliens'), and for a film the length has to fit
the disc's main title, so a remake or a namesake is never picked: "The Thing" on a 109-minute
disc is the 1982 film, not the 2011 one (103 min) or the 1951 one (87 min)."""

from __future__ import annotations

import json
import urllib.parse
from dataclasses import dataclass

from discrip import imdb
from discrip.logsetup import log

LENGTH_SLACK = 0.12          # a disc may run this much longer/shorter than the listed runtime
LENGTH_SLACK_MIN = 600       # ... and always 10 minutes (credits, logos, PAL speed-up)
SHOW_FILM_SLACK = 0.06       # a series box's film is found by length alone, so it has to fit closer
SHOW_FILM_SLACK_MIN = 300


@dataclass
class Found:
    name: str
    year: int | None
    kind: str                # movie | tv
    minutes: int | None
    source: str              # TMDB | IMDb
    popularity: float = 0.0


def fits(minutes: int | None, duration: int | None) -> bool | None:
    """Does a listed runtime fit the disc's title? None when either is unknown."""
    if not minutes or not duration:
        return None
    return abs(minutes * 60 - duration) <= max(LENGTH_SLACK_MIN, LENGTH_SLACK * duration)


def best(found: list[Found], duration: int | None) -> Found | None:
    """The match whose length fits (most popular first); one with an unknown length only when no
    listed length contradicts it; None when every known length is wrong."""
    if not found:
        return None
    by_pop = sorted(found, key=lambda f: -f.popularity)
    if duration:
        good = [f for f in by_pop if fits(f.minutes, duration)]
        if good:            # the closest length wins; popularity only between near-equal lengths
            return min(good, key=lambda f: (abs(f.minutes * 60 - duration) // 180, -f.popularity))
        unknown = [f for f in by_pop if fits(f.minutes, duration) is None]
        return unknown[0] if unknown else None
    return by_pop[0]


def _tmdb_movies(api_key: str, query: str, fetch=None, exact: bool = True) -> list[Found]:
    """TMDB's films called `query` (exact=False: every film the search returns, each with its length)."""
    from discrip.series import TMDB_API, _tmdb_auth
    from discrip.thediscdb import _urllib_fetch
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    q = urllib.parse.urlencode({**key_param, "query": query})
    try:
        results = json.loads(fetch(f"{TMDB_API}/search/movie?{q}", None, headers, 10)).get("results") or []
    except Exception as exc:  # noqa: BLE001 - optional, never fatal
        log.info("TMDB movie search failed: %s", exc)
        return []
    want = imdb.key(query)
    out = []
    for r in results[:10]:
        if exact and want not in imdb.keys(r.get("title") or "") + imdb.keys(r.get("original_title") or ""):
            continue
        year = (r.get("release_date") or "")[:4]
        minutes = None
        if len(out) < 4 or not exact:             # the length is only in the film's own record
            try:
                p = urllib.parse.urlencode(key_param)
                detail = json.loads(fetch(f"{TMDB_API}/movie/{r['id']}" + (f"?{p}" if p else ""), None, headers, 10))
                minutes = detail.get("runtime") or None
            except Exception as exc:  # noqa: BLE001
                log.debug("TMDB movie details failed: %s", exc)
        out.append(Found(r.get("title") or query, int(year) if year.isdigit() else None, "movie", minutes, "TMDB",
                         float(r.get("popularity") or 0)))
    return out


def _imdb_movies(cache_dir, query: str) -> list[Found]:
    return [Found(t.title, t.year, "movie", t.minutes, "IMDb", float(t.votes))
            for t in imdb.search(cache_dir, query, "movie")]


def find_movie(cfg, query: str, duration: int | None = None, fetch=None) -> Found | None:
    """The film called `query` whose length fits `duration` (seconds): TMDB, then IMDb."""
    if not query:
        return None
    if cfg.tmdb.api_key:
        found = best(_tmdb_movies(cfg.tmdb.api_key, query, fetch), duration)
        if found:
            return found
    if cfg.imdb.enabled:
        return best(_imdb_movies(cfg.cache_dir, query), duration)
    return None


def show_films(cfg, show: str, fetch=None) -> list[Found]:
    """The films TMDB finds for a show's name (a series box's films: The End of Evangelion on
    a Neon Genesis Evangelion disc). Their names need not match: the length decides (pick_film)."""
    if not show or not cfg.tmdb.api_key:
        return []
    return _tmdb_movies(cfg.tmdb.api_key, show, fetch, exact=False)


def _fits_close(minutes: int | None, duration: int) -> bool:
    return bool(minutes) and abs(minutes * 60 - duration) <= max(SHOW_FILM_SLACK_MIN, SHOW_FILM_SLACK * duration)


def film_candidates(films: list[Found], duration: int | None, taken=()) -> list[Found]:
    """The show's films whose listed length fits the title, best fit first; never one already
    used for another film of the disc, never one of unknown length (the name proves nothing here)."""
    if not duration:
        return []
    used = {(f.name, f.year) for f in taken}
    good = [f for f in films if _fits_close(f.minutes, duration) and (f.name, f.year) not in used]
    return sorted(good, key=lambda f: (abs(f.minutes * 60 - duration) // 180, -f.popularity))


def pick_film(films: list[Found], duration: int | None, taken=()) -> Found | None:
    found = film_candidates(films, duration, taken)
    return found[0] if found else None


def imdb_check(cfg, film: Found, duration: int) -> bool | None:
    """Second opinion on a film found by length alone: True when IMDb has a film of that name
    (and year, give or take one) whose length fits the disc too, False when IMDb has it but its
    length doesn't fit, None when IMDb doesn't know it (or is off / not downloaded yet)."""
    if not cfg.imdb.enabled:
        return None
    hits = []
    for k in imdb.keys(film.name):
        hits = [t for t in imdb.search(cfg.cache_dir, k, "movie")
                if not film.year or not t.year or abs(t.year - film.year) <= 1]
        if hits:
            break
    if not hits:
        return None
    return any(_fits_close(t.minutes, duration) for t in hits)


def match_show_film(cfg, films: list[Found], duration: int | None, taken=()) -> tuple[Found | None, bool | None]:
    """(film, confirmed): the best-fitting film that IMDb doesn't contradict. confirmed is True
    when IMDb agrees on the length, None when IMDb had no say."""
    for f in film_candidates(films, duration, taken):
        ok = imdb_check(cfg, f, duration)
        if ok is False:
            log.info("TMDB's %s (%s, %s min) fits the length, but IMDb's length doesn't: not it",
                     f.name, f.year or "?", f.minutes)
            continue
        return f, ok
    return None, None


def imdb_kind(cfg, query: str) -> tuple[str, str]:
    """("movie" | "tv", reason) from IMDb when its best-known title of exactly that name says so."""
    if not cfg.imdb.enabled or not query:
        return "", ""
    hits = imdb.search(cfg.cache_dir, query)
    if not hits:
        return "", ""
    kind = hits[0].kind
    return kind, f"IMDb: {query!r} is a {'TV show' if kind == 'tv' else 'movie'}"
