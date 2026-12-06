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
    linked: bool = False     # linked to the show on Wikidata (based on it, its series or franchise)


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


def _tmdb_movies(api_key: str, query: str, fetch=None, exact: bool = True, langs=()) -> list[Found]:
    """TMDB's films called `query` (exact=False: every film the search returns, each with its length).
    A film TMDB marks "adult" is searched for when nothing else is found. A film whose original
    language is one of `langs` goes by its original title (series.local_name)."""
    from discrip.series import local_name
    from discrip.series import TMDB_API, _tmdb_auth
    from discrip.thediscdb import _urllib_fetch
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    results = []
    try:
        for adult in (False, True):
            q = urllib.parse.urlencode({**key_param, "query": query, **({"include_adult": "true"} if adult else {})})
            results = json.loads(fetch(f"{TMDB_API}/search/movie?{q}", None, headers, 10)).get("results") or []
            if results:
                break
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
        name = local_name(r.get("title") or query, r.get("original_title") or "", r.get("original_language") or "", langs)
        out.append(Found(name, int(year) if year.isdigit() else None, "movie", minutes, "TMDB",
                         float(r.get("popularity") or 0)))
    return out


def _imdb_movies(cache_dir, query: str) -> list[Found]:
    return [Found(t.title, t.year, "movie", t.minutes, "IMDb", float(t.votes))
            for t in imdb.search(cache_dir, query, "movie")]


def _langs(cfg) -> list[str]:
    """Your languages (audio and subtitles): a film in one of them goes by its original title."""
    lc = getattr(cfg, "languages", None)
    return list(dict.fromkeys([*(getattr(lc, "audio", None) or []), *(getattr(lc, "subtitles", None) or [])]))


def find_movie(cfg, query: str, duration: int | None = None, fetch=None) -> Found | None:
    """The film called `query` whose length fits `duration` (seconds): TMDB, then IMDb."""
    if not query:
        return None
    if cfg.tmdb.api_key:
        found = best(_tmdb_movies(cfg.tmdb.api_key, query, fetch, langs=_langs(cfg)), duration)
        if found:
            return found
    if cfg.imdb.enabled:
        return best(_imdb_movies(cfg.cache_dir, query), duration)
    return None


def find_by_initials(cfg, letters: str, duration: int | None) -> Found | None:
    """A disc label of initials ('JD_MTM_EURO'): the film whose title has those initials ('Jeff Dunham:
    Minding the Monsters') and whose length fits the main title (IMDb's data files). The best-known
    one when several fit; None when none does (or IMDb is off)."""
    if not letters or not duration or not cfg.imdb.enabled:
        return None
    hits = [t for t in imdb.by_initials(cfg.cache_dir, letters, round(duration / 60)) if fits(t.minutes, duration)]
    if not hits:
        return None
    if len(hits) > 1:
        log.info("Films with the initials %s that fit: %s", letters,
                 "; ".join(f"{t.title} ({t.year}, {t.votes} votes)" for t in hits[:5]))
    t = hits[0]
    return Found(t.title, t.year, "movie", t.minutes, "IMDb", float(t.votes or 0))


def show_films(cfg, show: str, fetch=None, tmdb_id: int | None = None) -> list[Found]:
    """The films of a show, for a series box's films (Serenity for Firefly, The End of Evangelion for
    Neon Genesis Evangelion): the films based on the show or of its series or franchise, as Wikidata
    links them (linked_films, marked `linked`), then the films TMDB finds for the show's name that
    Wikidata lacks (their names need not match: the length decides, pick_film; linked films first)."""
    if not show or not cfg.tmdb.api_key:
        return []
    if tmdb_id is None:
        from discrip import series
        try:
            found = series.tmdb_search(cfg.tmdb.api_key, "tv", show, None, fetch)
        except Exception:  # noqa: BLE001
            found = None
        tmdb_id = int(found["id"]) if found else None
    linked = (linked_films(cfg, tmdb_id, fetch) or []) if tmdb_id is not None else []
    named = _tmdb_movies(cfg.tmdb.api_key, show, fetch, exact=False)    # what Wikidata lacks (Death (True)²)
    have = {(imdb.key(f.name), f.year) for f in linked}
    return linked + [f for f in named if (imdb.key(f.name), f.year) not in have]


WIKIDATA_API = "https://www.wikidata.org/w/api.php"
FILMS_CACHE_DAYS = 30


def linked_films(cfg, tmdb_tv_id: int, fetch=None) -> list[Found] | None:
    """The films Wikidata links to a TV show (TMDB id): based on it (P144), part of its series
    (P179), of its franchise (P8345), or listed as its derivative works (P4969); each with its TMDB
    name, year and length. [] when Wikidata knows the show and no film; None when that can't be
    known (no Wikidata link, no answer), so the caller may search by name. Kept 30 days per show."""
    import time
    from discrip.series import TMDB_API, _tmdb_auth
    from discrip.thediscdb import USER_AGENT, _urllib_fetch
    fetch = fetch or _urllib_fetch
    cache = cfg.cache_dir / "show_films" / f"tv-{tmdb_tv_id}.json"
    try:
        if time.time() - cache.stat().st_mtime < FILMS_CACHE_DAYS * 86400:
            return [Found(**d) for d in json.loads(cache.read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        pass
    headers, key_param = _tmdb_auth(cfg.tmdb.api_key)
    wd_headers = {"User-Agent": f"{USER_AGENT} (disc ripping tool)", "Accept": "application/json"}

    def wikidata(**params):
        q = urllib.parse.urlencode({**params, "format": "json"})
        return json.loads(fetch(f"{WIKIDATA_API}?{q}", None, wd_headers, 20))

    def ids(claims, prop):
        return [c["mainsnak"]["datavalue"]["value"]["id"] for c in claims.get(prop, [])
                if "datavalue" in c.get("mainsnak", {}) and isinstance(c["mainsnak"]["datavalue"]["value"], dict)]
    try:
        p = urllib.parse.urlencode(key_param)
        wd = json.loads(fetch(f"{TMDB_API}/tv/{tmdb_tv_id}/external_ids" + (f"?{p}" if p else ""),
                              None, headers, 10)).get("wikidata_id")
        if not wd:
            return None
        claims = wikidata(action="wbgetentities", ids=wd, props="claims")["entities"][wd].get("claims", {})
        terms = [f"P144={wd}", f"P179={wd}"] + [f"P8345={f}" for f in ids(claims, "P8345")[:3]]
        hits = wikidata(action="query", list="search", srlimit=50,      # only items with a TMDB film id
                        srsearch="haswbstatement:" + "|".join(terms) + " haswbstatement:P4947")["query"]["search"]
        items = list(dict.fromkeys(ids(claims, "P4969") + [h["title"] for h in hits]))[:50]
        tmdb_ids = []
        if items:
            for e in wikidata(action="wbgetentities", ids="|".join(items), props="claims")["entities"].values():
                for c in e.get("claims", {}).get("P4947", []):          # TMDB movie id
                    v = c.get("mainsnak", {}).get("datavalue", {}).get("value")
                    if v and str(v).isdigit():
                        tmdb_ids.append(int(v))
    except Exception as exc:  # noqa: BLE001 - Wikidata busy or down: search by name instead
        log.info("Films of the show on Wikidata: no answer (%s); searching TMDB by the show's name", exc)
        return None
    films = []
    for mid in list(dict.fromkeys(tmdb_ids))[:20]:
        try:
            d = json.loads(fetch(f"{TMDB_API}/movie/{mid}" + (f"?{p}" if p else ""), None, headers, 10))
        except Exception as exc:  # noqa: BLE001
            log.debug("TMDB movie %s: %s", mid, exc)
            continue
        year = (d.get("release_date") or "")[:4]
        films.append(Found(d.get("title") or "", int(year) if year.isdigit() else None, "movie",
                           d.get("runtime") or None, "TMDB", float(d.get("popularity") or 0), linked=True))
    log.info("Films of the show (Wikidata %s): %s", wd,
             "; ".join(f"{f.name} ({f.year}, {f.minutes or '?'} min)" for f in films) or "none")
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps([f.__dict__ for f in films], ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return films


def _fits_close(minutes: int | None, duration: int) -> bool:
    return bool(minutes) and abs(minutes * 60 - duration) <= max(SHOW_FILM_SLACK_MIN, SHOW_FILM_SLACK * duration)


def film_candidates(films: list[Found], duration: int | None, taken=()) -> list[Found]:
    """The show's films whose listed length fits the title, best fit first; never one already
    used for another film of the disc, never one of unknown length (the name proves nothing here)."""
    if not duration:
        return []
    used = {(f.name, f.year) for f in taken}
    good = [f for f in films if _fits_close(f.minutes, duration) and (f.name, f.year) not in used]
    return sorted(good, key=lambda f: (abs(f.minutes * 60 - duration) // 180, not f.linked, -f.popularity))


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
