"""What the window's info card shows about the disc in the drive: a film's facts (genre, length, director,
cast, ...) or the season's episode list with the episodes that are on this disc.

Everything here is optional: without an answer from TMDB the card shows the little DiscRip knows itself."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field

from discrip import imdb, series
from discrip.logsetup import log


@dataclass
class FilmFacts:
    name: str
    year: int | None = None
    tagline: str = ""
    overview: str = ""
    rows: list[tuple[str, str]] = field(default_factory=list)      # ("Genre", "Horror, Science Fiction")


@dataclass
class Row:
    """One line of the episode list."""
    code: str                 # "3", "1-2" or "S02E01" (a disc with more than one season)
    numbers: list[int]        # the season's episodes it covers ([] = another season)
    title: str
    minutes: int
    overview: str = ""


def _get(api_key: str, path: str, fetch: Callable | None, **params) -> dict:
    from discrip.thediscdb import _urllib_fetch
    headers, key_param = series._tmdb_auth(api_key)
    q = urllib.parse.urlencode({**key_param, "language": "en-US", **params})
    return json.loads((fetch or _urllib_fetch)(f"{series.TMDB_API}/{path}?{q}", None, headers, 10)) or {}


def fmt_runtime(minutes: int) -> str:
    """117 -> '1 h 57 min', 45 -> '45 min'."""
    h, m = divmod(int(minutes), 60)
    return " ".join(x for x in (f"{h} h" if h else "", f"{m} min" if m or not h else "") if x)


def _age_limit(detail: dict) -> str:
    """The film's age rating: the Danish one, else the American ('15 (DK)', 'R (US)')."""
    found = {}
    for country in (detail.get("release_dates") or {}).get("results") or []:
        for release in country.get("release_dates") or []:
            if release.get("certification"):
                found.setdefault(country.get("iso_3166_1"), release["certification"])
    return next((f"{found[c]} ({c})" for c in ("DK", "US") if c in found), "")


def film_facts(cfg, name: str, year: int | None, fetch: Callable | None = None) -> FilmFacts:
    """The film's facts from TMDB; its length from IMDb's data files when TMDB doesn't know it (or there
    is no TMDB key). Never raises."""
    facts = FilmFacts(name, year)
    detail = {}
    if cfg.tmdb.api_key:
        try:
            found = series.tmdb_search(cfg.tmdb.api_key, "movie", name, year, fetch)
            if found:
                detail = _get(cfg.tmdb.api_key, f"movie/{found['id']}", fetch,
                              append_to_response="credits,release_dates")
        except Exception as exc:  # noqa: BLE001 - optional, never fatal
            log.info("Facts about %s from TMDB: %s", name, exc)
    if not detail:
        if cfg.imdb.enabled:
            hit = next((t for t in imdb.search(cfg.cache_dir, name, "movie") if not year or t.year == year), None)
            if hit and hit.minutes:
                facts.rows.append(("Runtime", fmt_runtime(hit.minutes)))
        return facts
    names = lambda key, n=9: ", ".join(x["name"] for x in (detail.get(key) or [])[:n] if x.get("name"))  # noqa: E731
    credits = detail.get("credits") or {}
    directors = [p["name"] for p in credits.get("crew") or [] if p.get("job") == "Director" and p.get("name")]
    cast = [p["name"] for p in (credits.get("cast") or [])[:5] if p.get("name")]
    language = next((x.get("english_name") or "" for x in detail.get("spoken_languages") or []
                     if x.get("iso_639_1") == detail.get("original_language")), "")
    votes = int(detail.get("vote_count") or 0)
    original = detail.get("original_title") or ""
    facts.tagline, facts.overview = detail.get("tagline") or "", detail.get("overview") or ""
    facts.rows = [(what, text) for what, text in (
        ("Original title", original if imdb.key(original) != imdb.key(name) else ""),
        ("Genre", names("genres")),
        ("Runtime", fmt_runtime(detail["runtime"]) if detail.get("runtime") else ""),
        ("Rating", f"{detail.get('vote_average') or 0:.1f} of 10 on TMDB" if votes else ""),
        ("Age limit", _age_limit(detail)),
        ("Released", detail.get("release_date") or ""),
        ("Director", ", ".join(directors[:3])),
        ("Cast", ", ".join(cast)),
        ("Language", language),
        ("Country", names("production_countries", 3)),
        ("Studio", names("production_companies", 2)),
    ) if text]
    return facts


def season_list(session) -> dict:
    """What the card needs of a season, copied from the rip's session: the window reads it while the rip
    goes on working with the session itself."""
    return {"show": session.show, "season": session.season, "year": session.year, "tmdb_id": session.tmdb_id,
            "titles": {int(k): v for k, v in session.episode_titles.items() if str(k).isdigit() and int(k) >= 1},
            "minutes": list(session.episode_runtimes), "dvd_order": session.titles_source == "tmdb-dvd"}


def season_overviews(cfg, season: dict, fetch: Callable | None = None) -> dict[int, str]:
    """{episode: what it is about} from TMDB. IMDb and TMDB can number a season differently: an episode
    whose title TMDB has at another number gets that one's text. Never raises."""
    if not cfg.tmdb.api_key or not season.get("tmdb_id"):
        return {}
    try:
        if season.get("dvd_order"):
            session = series.Session(season["show"], season["season"], tmdb_id=season["tmdb_id"])
            episodes = dict(enumerate(series.tmdb_dvd_episodes(cfg.tmdb.api_key, session, fetch), 1))
        else:
            data = _get(cfg.tmdb.api_key, f"tv/{season['tmdb_id']}/season/{season['season']}", fetch)
            episodes = {int(e["episode_number"]): e for e in data.get("episodes") or [] if e.get("episode_number")}
    except Exception as exc:  # noqa: BLE001 - optional, never fatal
        log.info("Episode texts of %s from TMDB: %s", season["show"], exc)
        return {}
    by_name = {imdb.key(e.get("name") or ""): n for n, e in episodes.items()}
    out = {}
    for n in set(season["titles"]) | set(episodes):
        e = episodes.get(by_name.get(imdb.key(season["titles"].get(n, "")) or None, n))
        if e and e.get("overview"):
            out[n] = e["overview"]
    return out


def _on_disc(p) -> bool:
    """The title is an episode on this disc: one that is ripped, or left out only because you have it."""
    return p.kind == "episode" and p.episode is not None and (
        p.include or (p.note or "").startswith(("already ripped", "in your library")))


def split_season(season: dict, plans, overviews: dict[int, str] | None = None) -> tuple[list[Row], list[Row]]:
    """(the episodes on this disc, the season's other episodes). An episode's length is the disc's own
    when it is on it, else the listed one."""
    overviews = overviews or {}
    here, covered = [], set()
    for p in sorted((p for p in plans or () if _on_disc(p)), key=lambda p: (p.season, p.episode)):
        mine = p.season == season["season"]
        numbers = p.numbers if mine else []
        code = (f"{numbers[0]}-{numbers[-1]}" if len(numbers) > 1 else str(numbers[0])) if mine else p.code
        title = p.episode_title or " / ".join(x for x in (season["titles"].get(n, "") for n in numbers) if x)
        here.append(Row(code, numbers, title, round(p.title.duration / 60),
                        " ".join(overviews[n] for n in numbers if overviews.get(n))))
        covered.update(numbers)
    minutes = season["minutes"]
    rest = [Row(str(n), [n], season["titles"].get(n, ""), int(minutes[n - 1] or 0) if n <= len(minutes) else 0,
                overviews.get(n, ""))
            for n in range(1, max([*season["titles"], len(minutes), 0]) + 1) if n not in covered]
    return here, rest
