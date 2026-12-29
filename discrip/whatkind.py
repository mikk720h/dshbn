"""Film or series, worked out: when the disc's own titles leave a doubt, TMDB's lengths settle it, and you are only
asked when they can't. Also a mini-series in a few long parts, which looks like films."""

from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import replace

from discrip import lookup, series
from discrip.logsetup import log
from discrip.naming import clean_label
from discrip.series import ModeGuess
from discrip.titlepick import FEATURE_MIN, long_extras, other_angles

LONG_PART = 45 * 60              # a mini-series' part is at least this long
MOST_PARTS = 8                   # and there are no more of them than this
PART_FIT = 0.12                  # share of its length a part may be off TMDB's
_BONUS = re.compile(r"(?i)bonus|extras?\b|special[\W_]*features?|making[\W_]*of|supplement")


def _get(cfg, path: str, fetch=None) -> dict:
    headers, key = series._tmdb_auth(cfg.tmdb.api_key)
    q = urllib.parse.urlencode(key)
    return json.loads((fetch or series._urllib_fetch)(f"{series.TMDB_API}/{path}" + (f"?{q}" if q else ""), None,
                                                      headers, 10))


def long_parts(info) -> list:
    """The disc's long titles that aren't copies of each other or all of them in one, in disc order."""
    from discrip.titlepick import duplicates, find_play_all
    long = [t for t in info.titles if t.duration >= LONG_PART]
    out = [t for t in long if t.id not in find_play_all(long) and t.id not in duplicates(long)]
    whole = max(out, key=lambda t: t.duration, default=None)
    rest = [t for t in out if t is not whole]
    if len(rest) >= 2 and abs(whole.duration - sum(t.duration for t in rest)) <= 0.03 * whole.duration:
        out = rest                                       # the parts, and the whole story in one title
    return out


def _fit(parts: list, minutes: list[int]) -> bool:
    """The disc's parts, in order, are as long as episodes that follow each other in the list."""
    n = len(parts)
    return any(all(m and abs(t.duration / 60 - m) <= max(4, PART_FIT * m) for t, m in zip(parts, minutes[i:i + n]))
               for i in range(len(minutes) - n + 1))


def mini_series(cfg, info, fetch=None) -> tuple[ModeGuess, int] | None:
    """(guess, the longest an episode may be) for a story in a few long parts ('Shogun', 'It'): TMDB has a series of
    that name, of so few episodes, and the disc's long titles are as long as its episodes. None otherwise."""
    parts = long_parts(info)
    if not cfg.tmdb.api_key or not 1 < len(parts) <= MOST_PARTS:
        return None
    try:
        for name in dict.fromkeys([clean_label(info.label), *series.show_variants(info.label)]):
            show = series.tmdb_search(cfg.tmdb.api_key, "tv", name, None, fetch) if name else None
            if not show:
                continue
            about = _get(cfg, f"tv/{show['id']}", fetch)
            count = int(about.get("number_of_episodes") or 0)
            if not count or not (count <= MOST_PARTS or about.get("type") == "Miniseries"):
                continue
            seasons = [s["season_number"] for s in about.get("seasons") or [] if s.get("season_number")]
            for n in seasons[:3]:
                minutes = [int(e.get("runtime") or 0)
                           for e in _get(cfg, f"tv/{show['id']}/season/{n}", fetch).get("episodes") or []]
                if _fit(parts, minutes):
                    longest = max(t.duration for t in parts)
                    return (ModeGuess("series", False, f"TMDB: {show.get('name') or name!r} is a series in {count} "
                                                       f"long parts, and this disc holds {len(parts)} of them"),
                            int(longest * 1.05) + 60)
    except Exception as exc:  # noqa: BLE001 - only a help
        log.info("Mini-series? TMDB didn't answer (%s)", exc)
    return None


def _film_fits(cfg, label: str, title, fetch=None) -> str:
    """'Fargo (1996) is 98 min' when a film of the disc's name is as long as the title."""
    if title is None:
        return ""
    found = lookup.find_movie(cfg, clean_label(label), title.duration, fetch)
    if found and lookup.fits(found.minutes, title.duration):
        return f"the film {found.name} ({found.year or '?'}) is {found.minutes} min, like title {title.id}"
    return ""


def _of_the_series(label: str, session) -> bool:
    """The disc's name points to the series being ripped, or to a disc of some set."""
    labels = [d.get("label", "") for d in session.discs.values()]
    return bool(series.same_box(label, labels, session.show) or series.DISC_OF_A_SET_RE.search(label)
                or any(series.same_show(v, session.show) for v in series.show_variants(label)))


def maybe_film(cfg, sc, session, guess: ModeGuess) -> ModeGuess:
    """Three extras of one length were enough for "series" without asking while a series is being ripped. Not when the
    disc has another name and a title as long as a film that isn't its episodes in one: then you are asked."""
    if guess.mode != "series" or guess.confirm or sc.db or _of_the_series(sc.label or "", session):
        return guess
    from discrip.titlepick import find_play_all
    eps = series.episode_candidates(sc.info, cfg.series)
    film = max(sc.info.titles, key=lambda t: t.duration, default=None)
    if film is None or film in eps or film.duration < FEATURE_MIN or film.id in find_play_all(sc.info.titles):
        return guess
    if film.segments and all(t.segments for t in eps):               # a Blu-ray: its clips say what a title holds
        if any(set(t.segments) & set(film.segments) for t in eps):
            return guess
    elif series._feature_title(sc.info, eps, cfg.series) is None:    # a DVD: only the lengths do
        return guess
    return ModeGuess("movie", True, f"title {film.id} ({film.duration // 60} min) is as long as a film and "
                                    f"'{sc.label}' isn't one of {session.show}'s discs")


def film_meanwhile(cfg, sc, session, fetch=None) -> ModeGuess | None:
    """A film put in while a series is being ripped (Ernest & Celestine during Lost): the disc's own name is a film
    as long as one of its long titles, and nothing in the name points to the series. Without this its extras and
    angles are counted as episodes. None when that isn't sure."""
    label = sc.label or ""
    if sc.db or _of_the_series(label, session):
        return None
    angles = other_angles(sc.info.titles)
    extras = long_extras(sc.info.titles, cfg.languages)
    long_titles = sorted((t for t in sc.info.titles if t.duration >= FEATURE_MIN and t.id not in angles),
                         key=lambda t: (t.id in extras, -t.duration))
    for t in long_titles[:3]:
        try:
            film = _film_fits(cfg, label, t, fetch)
        except Exception as exc:  # noqa: BLE001 - then you are asked
            log.info("Film or series? It couldn't be looked up (%s)", exc)
            return None
        if film:
            return ModeGuess("movie", False, film)
    return None


def settle(cfg, info, guess: ModeGuess, season_fits=lambda: None, fetch=None) -> ModeGuess:
    """The guess, made sure when only one of the two answers holds up. `season_fits()`: a season whose episodes are as
    long as this disc's, or None. Still a question when both hold up, or neither."""
    if not guess.confirm:
        return guess
    eps = series.episode_candidates(info, cfg.series)
    longest = max(info.titles, key=lambda t: t.duration, default=None)
    alone = longest if longest is not None and longest.duration >= 40 * 60 and (len(eps) < 3 or longest not in eps) \
        else None
    try:
        film = _film_fits(cfg, info.label, alone, fetch)
        season = season_fits() if len(eps) >= 2 else None
    except Exception as exc:  # noqa: BLE001 - then you are asked
        log.info("Film or series? It couldn't be looked up (%s)", exc)
        return guess
    if film and not season:
        return ModeGuess("movie", False, film)
    if season and not film:
        return ModeGuess("series", False, f"the titles are as long as season {season[0]}'s episodes")
    if not film and guess.mode == "series" and len(eps) >= 3 and not _BONUS.search(info.label or "") \
            and series._feature_title(info, eps, cfg.series) is None:
        return replace(guess, confirm=False)            # three or more of one length, nothing as long as a film
    return guess
