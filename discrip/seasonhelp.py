"""What DiscRip can work out about a season by itself, so a disc needs no typing:

- how many episodes a DVD holds, from the show's other seasons (`learned_count`, `learned_first`);
- a disc that holds the end of one season and the start of the next (`next_season_starts`);
- an anime disc's openings and endings without text (`name_creditless`).
"""

from __future__ import annotations

from discrip.logsetup import log

FIT = 1.5                      # minutes an episode may be off, on average, to belong to a season
CREDITLESS = (80, 110)         # seconds: an anime opening or ending is a minute and a half


# --------------------------------------------------------------------------- episodes per disc

def _disc_no(d: dict) -> int | None:
    from discrip import series
    return d.get("disc") or series.label_disc(d.get("label", ""))


def _per_disc(session) -> dict[int, int]:
    """{disc number: how many episodes it had} for one season."""
    out: dict[int, int] = {}
    for d in session.discs.values():
        n, eps = _disc_no(d), d.get("episodes") or []
        if n and eps and not d.get("forgotten"):
            out[n] = out.get(n, 0) + len(eps)
    return out


def _other_seasons(sessions, session) -> list[dict[int, int]]:
    from discrip import series
    return [c for s in sessions if s.season != session.season and s.season and series.same_show(s.show, session.show)
            and (c := _per_disc(s))]


def lacking(session, key: str, wanted: dict[str, list[str]]) -> dict[int, str]:
    """{episode of this disc: "no Danish sound"} when at least three others of the season, and nearly all of them, do
    have it. `wanted`: {"audio": [...], "subtitle": [...]}, your languages. A disc's "languages" say what each episode
    has: {"5": {"audio": ["dan"], "subtitle": []}}."""
    from discrip.tracks import lang_name
    have = {int(n): langs for d in session.discs.values() if not d.get("forgotten")
            for n, langs in (d.get("languages") or {}).items()}
    here = [int(n) for n in (session.discs.get(key) or {}).get("languages") or {}]
    out: dict[int, str] = {}
    for n in here:
        others = [langs for m, langs in have.items() if m != n]
        if len(others) < 3:
            continue
        gone = []
        for kind, word in (("audio", "sound"), ("subtitle", "subtitles")):
            for lang in wanted.get(kind) or []:
                share = sum(lang in (o.get(kind) or []) for o in others) / len(others)
                if lang not in (have[n].get(kind) or []) and share >= 0.8:
                    gone.append(f"{lang_name(lang)} {word}")
        if gone:
            out[n] = "no " + " and no ".join(gone)
    return out


_fetched: set = set()


def fetch_show(cfg, session, fetch=None) -> bool:
    """With a show's first disc: the names and lengths of every season's episodes and the posters, in the background,
    into DiscRip's cache. The next discs start faster, also without internet. Once a show while DiscRip runs."""
    import json
    import urllib.parse

    from discrip import series
    from discrip.logsetup import log
    if not cfg.tmdb.api_key or not session.tmdb_id or session.tmdb_id in _fetched:
        return False
    _fetched.add(session.tmdb_id)
    get = fetch or series._urllib_fetch
    try:
        headers, key = series._tmdb_auth(cfg.tmdb.api_key)
        q = urllib.parse.urlencode(key)
        about = json.loads(get(f"{series.TMDB_API}/tv/{session.tmdb_id}" + (f"?{q}" if q else ""), None, headers, 10))
        seasons = [s["season_number"] for s in about.get("seasons") or [] if s.get("season_number")]
        for n in seasons:
            other = series.Session(session.show, n, year=session.year, tmdb_id=session.tmdb_id, made=session.made)
            series.fill_titles(other, cfg, get)
            series.season_runtimes(other, cfg.tmdb.api_key, get)
        log.info("%s: names and lengths of all %d seasons are here, for the next discs", session.show, len(seasons))
        return True
    except Exception as exc:  # noqa: BLE001 - only to be quicker later
        _fetched.discard(session.tmdb_id)
        log.info("%s: the other seasons couldn't be fetched (%s)", session.show, exc)
        return False


def learned_count(sessions, session, disc: int | None) -> int:
    """How many episodes this disc number had in the show's other seasons; 0 when they don't agree or none
    is known."""
    if not disc:
        return 0
    counts = {c[disc] for c in _other_seasons(sessions, session) if disc in c}
    return counts.pop() if len(counts) == 1 else 0


def learned_first(sessions, session, disc: int | None, key: str = "") -> int | None:
    """The first episode of a disc put in out of turn (disc 3 before disc 2), from how many the discs
    before it had in the show's other seasons. None when the discs are in turn or it isn't known."""
    if not disc:
        return None
    mine = {k: d for k, d in session.discs.items() if k != key and not d.get("forgotten")}
    numbers = [_disc_no(d) for d in mine.values()]
    in_turn = (disc - 1 in numbers) if mine else disc == 1
    if in_turn or None in numbers or disc in numbers or (not mine and session.next_episode != 1):
        return None
    if disc == 1:
        first = 1
    else:
        found = set()
        for c in _other_seasons(sessions, session):
            if all(n in c for n in range(1, disc + 1)):       # it had this disc too: numbered from 1 each season
                found.add(1 + sum(c[n] for n in range(1, disc)))
        if len(found) != 1:
            return None
        first = found.pop()
    taken = {n for d in mine.values() for n in d.get("episodes") or []}
    return None if first in taken else first


# --------------------------------------------------------------------------- two seasons on one disc

def _off(plans, minutes) -> float:
    from discrip.series import full_length
    pairs = [(full_length(p.title) / 60, m) for p, m in zip(plans, minutes)]
    if not pairs or len(pairs) < len(plans) or not all(m for _, m in pairs):
        return 99.0
    return sum(abs(d - m) for d, m in pairs) / len(pairs)


def next_season_starts(plans, session, runtimes, following) -> int:
    """The disc holds the end of this season and the start of the next one: its last titles become season
    S+1, episodes 1, 2, ... Only when at least two titles come after the season's last episode, both ends
    fit TMDB's lengths, and nothing of the next season is ripped yet. `following()`: the next season's
    session with its list filled in, or None. Returns how many titles moved."""
    from discrip import series
    eps = [p for p in plans if p.include and p.kind == "episode"]
    if not eps or not runtimes or any(p.episode is None or p.episode_last or p.title_from == "user" for p in eps):
        return 0
    if any(p.season != session.season for p in eps):
        return 0
    left = len(runtimes) - series.first_number(plans, 1) + 1
    over = eps[max(left, 0):]
    if left < 1 or len(over) < 2 or _off(eps[:left], runtimes[-left:]) > FIT:
        return 0
    nxt = following()
    if nxt is None or series.titled_discs(nxt) or _off(over, nxt.episode_runtimes[:len(over)]) > FIT:
        return 0
    for n, p in enumerate(over, 1):
        p.season, p.episode, p.episode_last = nxt.season, n, None
        p.episode_title, p.title_from = "", ""
        p.note = "; ".join(x for x in (p.note, f"season {nxt.season} starts here") if x)
    session.following = nxt                      # its names, and where these episodes are remembered
    log.info("%s: the disc holds the last %d of season %d and the first %d of season %d", session.show, left,
             session.season, len(over), nxt.season)
    return len(over)


def following_session(cfg, store, session):
    """The next season's session (its file when there is one, else a new one that isn't saved), with its
    episode names and lengths; None when TMDB has no such season."""
    from discrip import series
    nxt = store.load(series.Session(session.show, session.season + 1).file_name) or \
        series.Session(session.show, session.season + 1)
    for f in ("year", "tmdb_id", "imdb_id", "made", "original_language", "original_title", "language_answer"):
        if not getattr(nxt, f):
            setattr(nxt, f, getattr(session, f))
    series.fill_titles(nxt, cfg)
    return nxt if series.season_runtimes(nxt, cfg.tmdb.api_key) else None


def show_complete(cfg, store, session, fetch=None) -> bool | None:
    """Every episode of every season of the session's show is in your library. Seasons that aren't out yet and the
    specials don't count. A season whose files were all moved elsewhere counts by what was ripped of it. None: it
    can't be told (no TMDB key, TMDB doesn't answer). Never raises."""
    import time
    from discrip import discinfo, series
    if not cfg.tmdb.api_key or not session.tmdb_id:
        return None
    try:
        seasons = discinfo._get(cfg.tmdb.api_key, f"tv/{session.tmdb_id}", fetch).get("seasons") or []
    except Exception as exc:  # noqa: BLE001 - asked again later
        log.info("TMDB's list of seasons of %s: %s", session.show, exc)
        return None
    today = time.strftime("%Y-%m-%d")
    out = [s for s in seasons if s.get("season_number") and s.get("air_date") and s["air_date"] <= today]
    if not out:
        return None
    for s in out:
        n = int(s["season_number"])
        mine = store.load(series.Session(session.show, n).file_name)
        listed = mine is not None and (series.titled_episodes(mine) or mine.episode_runtimes)
        count = series.season_length(mine) if listed else int(s.get("episode_count") or 0)
        have = series.library_episodes(cfg, session.show, n, session.year, session.tmdb_id, session.imdb_id)
        if not have and mine is not None:
            have = {e for d in mine.discs.values() for e in d.get("episodes") or []}
        missing = [e for e in range(1, count + 1) if e not in have]
        if missing or not count:
            log.info("%s isn't complete yet: season %d misses %d of its %d episodes", session.show, n, len(missing), count)
            return False
    return True


# --------------------------------------------------------------------------- creditless openings and endings

def name_creditless(plans, language: str) -> list:
    """An anime disc's extras of about a minute and a half, all as long as each other: its openings and
    endings without text. An even number is openings first, then endings (how the discs list them); else
    only 'Creditless' and a number. Titles that have a name keep it. Returns the ones named."""
    if language not in ("jpn", "ja"):
        return []
    found = [p for p in plans if p.kind == "extra" and not p.episode_title and p.note.startswith("extra (short)")
             and CREDITLESS[0] <= p.title.duration <= CREDITLESS[1]]
    if not found or max(p.title.duration for p in found) - min(p.title.duration for p in found) > 5:
        return []
    half = len(found) // 2
    for i, p in enumerate(found):
        if len(found) == 1:
            p.episode_title = "Creditless Opening or Ending"
        elif len(found) % 2:
            p.episode_title = f"Creditless Opening or Ending {i + 1}"
        else:
            p.episode_title = ("Creditless Opening" if i < half else "Creditless Ending") + \
                (f" {i % half + 1}" if half > 1 else "")
        p.note = "opening or ending without text (guess: its length)"
    return found
