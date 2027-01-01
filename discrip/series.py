"""TV series: movie-or-series detection, season sessions, episode planning, review, naming.

UI-independent: the CLI review prompt and the GUI review dialog both edit a list of
EpisodePlan through the helper functions at the bottom (toggle / renumber / move ...).
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from discrip.config import Config, SeriesConfig
from discrip.logsetup import log
from discrip.naming import safe_name
from discrip.robot import DiscInfo, Title
from discrip.thediscdb import USER_AGENT, DbDisc, _urllib_fetch
from discrip.titlepick import FEATURE_MIN, duplicates, find_play_all, match_db_titles
from discrip.dvdifo import cut_short, full_length

SIMILAR_LENGTH_RATIO = 1.6   # longest/shortest episode candidate for the "looks like a series" guess
DOUBLE_LENGTH = (1.8, 2.2)   # a title this many times the usual episode length holds two episodes
MIN_EXTRA_SECONDS = 60


# --------------------------------------------------------------------------- mode detection

@dataclass
class ModeGuess:
    mode: str              # movie | series
    confirm: bool          # True = a guess the user should confirm
    reason: str


def episode_candidates(info: DiscInfo, sc: SeriesConfig) -> list[Title]:
    play_all = find_play_all(info.titles)
    in_range = [t for t in info.titles if sc.min_episode_seconds <= full_length(t) <= sc.max_episode_seconds]
    dups = duplicates(in_range)
    return [t for t in in_range if t.id not in play_all and t.id not in dups]


SHORT_EPISODE = 3 * 60         # a cartoon this long can be an episode


def short_episode_limit(info: DiscInfo, sc: SeriesConfig) -> int:
    """A disc of short cartoons (6 minutes each): the shortest length that still counts as an episode on
    it, in seconds. 0 for any other disc: it has titles of a normal episode's length that aren't just the
    short ones played in a row."""
    short = sorted(full_length(t) for t in info.titles if SHORT_EPISODE <= full_length(t) < sc.min_episode_seconds)
    if len(short) < 3:
        return 0
    usual = short[len(short) // 2]
    alike = [d for d in short if 0.6 * usual <= d <= 1.6 * usual]
    if len(alike) < 3 or len(alike) < 0.6 * len(short):
        return 0
    longer = [t for t in info.titles if full_length(t) >= sc.min_episode_seconds]
    play_all = plays_all(info.titles, SHORT_EPISODE)
    return int(alike[0] * 0.9) if all(t.id in play_all for t in longer) else 0


def plays_all(titles: list[Title], min_part: int) -> set[int]:
    """The titles that are the others in a row. Of short episodes there can be more than find_play_all tries
    together, so one as long as all of them is found by its length."""
    out = find_play_all(titles, min_part=min_part)
    for t in titles:
        parts = [full_length(o) for o in titles if o.id != t.id and o.id not in out
                 and min_part <= full_length(o) < 0.95 * full_length(t)]
        if len(parts) > 2 and abs(sum(parts) - full_length(t)) <= max(60, 0.03 * full_length(t)):
            out.add(t.id)
    return out


# a label that names a season or a disc of a set: 'ONE_PIECE_S1_P1_D1', 'G51_48332D1', 'SHOW_DISC_2'
DISC_OF_A_SET_RE = re.compile(r"(?i)(?:^|[\W_])(?:S\d{1,2}|SEASON|SERIES)(?=[\W_]|$)|(?:D|DISC|DISK)[\W_]?\d{1,2}(?=[\W_.]|$)")
ALL_IN_ONE_MIN = 150 * 60      # one title this long (and nothing else of episode length) could be every episode


def same_box(label: str, session_labels=(), show: str = "") -> bool:
    """Is a disc with this label one of the active series' discs? Its label starts like one of
    theirs ('G51_52495D2' after 'G51_52495D1': five letters or more alike) or holds the show's
    name ('KyleXY_S2_D2' for Kyle XY). 'JD_MTM_EURO' during Heroes is not."""
    import re as _re
    norm = lambda s: _re.sub(r"[\W_]+", "", (s or "").lower())
    me = norm(label)
    if not me:
        return False
    if show and len(norm(show)) >= 3 and norm(show) in me:
        return True
    for other in session_labels or ():
        o = norm(other)
        n = 0
        while n < min(len(me), len(o)) and me[n] == o[n]:
            n += 1
        if n >= 5:
            return True
    return False


def detect_mode(info: DiscInfo, db: DbDisc | None, sc: SeriesConfig, requested: str = "auto",
                session_active: bool = False, name_kind: str = "", name_reason: str = "",
                session_labels=(), show: str = "") -> ModeGuess:
    """name_kind: what the disc's name says ("tv", "movie" or ""): see name_kind().
    session_labels / show: the active series' disc labels and name (same_box)."""
    if requested in ("movie", "series"):
        return ModeGuess(requested, False, f"--mode {requested}")
    if db and db.media_type:
        mode = "series" if db.media_type.lower() == "series" else "movie"
        return ModeGuess(mode, False, f"TheDiscDB: {db.media_type}")
    eps = episode_candidates(info, sc)
    if len(eps) >= 3:
        lengths = [t.duration for t in eps]
        if max(lengths) <= min(lengths) * SIMILAR_LENGTH_RATIO:
            # 3+ episodes of one length plus a TV name (label season or TMDB): sure enough not to ask
            sure = session_active or name_kind == "tv"
            return ModeGuess("series", not sure,
                             f"{len(eps)} titles of similar length ({min(lengths) // 60}-{max(lengths) // 60} min)"
                             + (f"; {name_reason}" if name_kind == "tv" else ""))
    if session_active:
        longest = max(info.titles, key=lambda t: t.duration, default=None)
        others = [t for t in eps if t is not longest]
        if longest is not None and longest.duration >= FEATURE_MIN and len(others) < 2 \
                and not same_box(info.label, session_labels, show) and not DISC_OF_A_SET_RE.search(info.label or ""):
            # an hour or more in one title, at most one other of episode length, and a label that is
            # none of the series' discs (nor names a season or disc number): a film. A very long title
            # alone could still be a disc of all episodes in one title: asked then, a film suggested
            return ModeGuess("movie", not others and longest.duration >= ALL_IN_ONE_MIN,
                             f"title {longest.id} ({longest.duration // 60} min) is feature length and "
                             f"'{info.label}' isn't one of {show or 'the series'}' discs")
        # a disc of the same box (HIMYM_S1_D3 after HIMYM_S1_D1 and D2) with nothing of feature length
        # is the series, however few titles the scan found (one cut short may see only a few): not asked
        sure = same_box(info.label, session_labels, show) and (longest is None or longest.duration < FEATURE_MIN)
        return ModeGuess("series", not sure,
                         f"{show} is the series being ripped" if show else "a series session is active")
    if name_kind == "tv" and eps:
        # the label itself names a season ("..._S1_..."): sure enough not to ask. TMDB alone is
        # not: many movies share a name with a show (Fargo, Westworld, Snowpiercer)
        if "names a season" in name_reason:
            return ModeGuess("series", False, name_reason)
        feature = _feature_title(info, eps, sc)
        if feature is not None:      # a long title that isn't a play-all of the episodes: likely the movie
            return ModeGuess("movie", True, f"{name_reason}, but title {feature.id} "
                                            f"({feature.duration // 60} min) looks like a feature film")
        if len(eps) < 2 and not _has_play_all(info, eps, sc):
            # one episode-length title and nothing holding more: a short film (early One Piece films run 55 min)
            return ModeGuess("movie", True, f"{name_reason}, but the disc holds just one title of episode length")
        return ModeGuess("series", True, name_reason or "the name is a TV show")
    if name_kind == "tv" and not eps:
        # a TV show's disc of one very long title with chapters (Murder Drones: 2:52, 8 chapters):
        # likely every episode in one title, cut apart at the chapters. Asked: it could be a long film
        longest = max(info.titles, key=lambda t: t.duration, default=None)
        if longest is not None and longest.duration >= ALL_IN_ONE_MIN and longest.chapters >= 2:
            return ModeGuess("series", True, f"{name_reason}; title {longest.id} ({longest.duration // 60} min, "
                                             f"{longest.chapters} chapters) may hold every episode")
    if name_kind == "movie":
        return ModeGuess("movie", False, name_reason or "the name is a movie")
    if name_kind == "tv" and "names a season" in name_reason:   # season in the label, no episode title: ask
        return ModeGuess("series", True, name_reason)
    # TMDB says TV but nothing on the disc is episode length: a movie of the same name
    return ModeGuess("movie", False, "no episode-like titles" + (f"; {name_reason}, but the disc holds no "
                                                                  "episode-length titles" if name_kind else ""))


def _has_play_all(info: DiscInfo, eps: list[Title], sc: SeriesConfig) -> bool:
    """True when a title longer than an episode is a whole number (2+) of episodes long."""
    if not eps:
        return False
    lengths = sorted(t.duration for t in eps)
    each = lengths[len(lengths) // 2]
    for t in info.titles:
        count = round(t.duration / each)
        if t.duration > sc.max_episode_seconds and count >= 2 and abs(t.duration - count * each) <= 0.15 * each:
            return True
    return False


def _feature_title(info: DiscInfo, eps: list[Title], sc: SeriesConfig) -> Title | None:
    """The longest title, when it is longer than an episode and not a whole number of episodes
    long (so not a play-all); else None."""
    longest = max(info.titles, key=lambda t: t.duration, default=None)
    if longest is None or longest.duration <= sc.max_episode_seconds or longest in eps:
        return None
    lengths = sorted(t.duration for t in eps)
    each = lengths[len(lengths) // 2]
    count = round(longest.duration / each)
    if count >= 2 and abs(longest.duration - count * each) <= 0.15 * each:
        return None
    return longest


# --------------------------------------------------------------------------- what the name says

# "S1", "S01", "SEASON_2", "SERIES 3", "S1D2", "S01E05" as a separate word of the label, after the
# name (a label starting with it is a title: the movie "Series 7: The Contenders")
_SEASON_RE = re.compile(r"\w[\s_.,-]+(?:S(?:EASON|ERIES)?[\s_.,-]?(\d{1,2}))(?:[DE]\d+)?(?=$|[\s_.,-])", re.IGNORECASE)
# season, part, volume and disc words that are not part of the show's name
_SHOW_NOISE_RE = re.compile(r"(?:^|[\s_.,-])(?:S(?:EASON|ERIES)?[\s_.,-]?\d{1,2}(?:[DE]\d+)?|P(?:ART|T)?[\s_.,-]?\d+"
                            r"|VOL(?:UME)?[\s_.,-]?\d+|(?:DIS[CK]|D)[\s_.,-]?\d+)(?=$|[\s_.,-])", re.IGNORECASE)


def label_season(label: str) -> int | None:
    """The season number a disc label names ('ONE_PIECE_S1_P1_D1' -> 1), or None."""
    m = _SEASON_RE.search(label or "")
    return int(m.group(1)) if m else None


_DISC_RE = re.compile(r"(?:^|[\s_.,-])(?:DIS[CK]|D)[\s_.,-]?(\d+)(?=$|[\s_.,-])|S\d{1,2}D(\d+)(?=$|[\s_.,-])", re.IGNORECASE)
_PART_RE = re.compile(r"(?:^|[\s_.,-])(?:P(?:ART|T)?|VOL(?:UME)?)[\s_.,-]?(\d+)(?=$|[\s_.,-])", re.IGNORECASE)


def label_disc(label: str) -> int | None:
    """The disc number a label names ('..._D2', 'DISC_2', 'S01D2' -> 2), or None."""
    m = _DISC_RE.search(label or "")
    return int(m.group(1) or m.group(2)) if m else None


def label_starts_season(label: str) -> bool:
    """True when the label is the season's first disc: disc 1 (or no disc number) of part 1 (or no part)."""
    part = _PART_RE.search(label or "")
    return (label_disc(label) or 1) == 1 and (int(part.group(1)) if part else 1) == 1


def show_from_label(label: str) -> str:
    """The show's name from a disc label without season/part/disc words: 'ONE_PIECE_S1_P1_D1' -> 'One Piece'."""
    from discrip.naming import clean_label
    prev, s = None, label or ""
    while prev != s:
        prev, s = s, _SHOW_NOISE_RE.sub("", s).strip(" _.,-")
    return clean_label(s) or clean_label(label)


def tmdb_show_name(api_key: str, show: str, fetch: Callable | None = None) -> str:
    """TMDB's spelling of a show ('KyleXY' -> 'Kyle XY') when its top TV result is that show; else
    `show` unchanged. Never raises."""
    return _tmdb_show_match(api_key, show, fetch) or show


def _tmdb_show_match(api_key: str, show: str, fetch: Callable | None = None, langs=()) -> str:
    """TMDB's name of the show called `show` (any spelling: 'KyleXY'), '' when TMDB has none."""
    if not api_key or not show:
        return ""
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    try:
        q = urllib.parse.urlencode({**key_param, "query": show})
        results = json.loads(fetch(f"{TMDB_API}/search/tv?{q}", None, headers, 10)).get("results") or []
    except Exception as exc:  # noqa: BLE001 - optional, never fatal
        log.info("TMDB show lookup failed: %s", exc)
        return ""
    for loose in (False, True):             # 'Tudors' is The Tudors, when no show is called just that
        for r in results[:5]:
            if same_show(r.get("name") or "", show, loose):
                return r["name"]
    from discrip.lookup import tmdb_by_local_title     # sold under a Danish title
    for d in tmdb_by_local_title(api_key, show, "tv", fetch, langs):
        name = result_name(api_key, "tv", d, langs, fetch)
        log.info("%r is what the show %s is called in one of your languages", show, name)
        return name
    return ""


def _tmdb_initials_match(api_key: str, show: str, fetch: Callable | None = None) -> str:
    """TMDB's name of the show whose initials `show` is ('Himym' -> 'How I Met Your Mother'), '' when
    none of its top TV results has them. Only for one word of 4 or more letters."""
    from discrip.imdb import initials
    letters = show.replace(" ", "").upper() if show else ""
    if not api_key or len(letters) < 4 or not letters.isalpha() or " " in show.strip():
        return ""
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    try:
        q = urllib.parse.urlencode({**key_param, "query": show})
        results = json.loads(fetch(f"{TMDB_API}/search/tv?{q}", None, headers, 10)).get("results") or []
    except Exception as exc:  # noqa: BLE001 - optional, never fatal
        log.info("TMDB show lookup failed: %s", exc)
        return ""
    for r in results[:5]:
        for name in (r.get("name") or "", r.get("original_name") or ""):
            if name and letters in initials(name):
                return r.get("name") or name
    return ""


# a region code glued to the name, with no space or underscore: 'FIREFLYUS' -> 'FIREFLY'
_GLUED_REGION_RE = re.compile(r"^(?P<name>[^\W\d_]{3,}?)(?:USA|US|UK|DK|EU|WW|NORDIC|SCANDINAVIAN|SCAN|GBR|GER|DEU"
                              r"|FRA|ESP|ITA|NLD|SWE|NOR|DAN|AUS)$", re.IGNORECASE)


def show_variants(label: str) -> list[str]:
    """The show's name from the label, and the same name with a region code glued to its end taken
    off ('FIREFLYUS_D1' -> ['Fireflyus', 'Firefly']). Which one is right only a lookup can say."""
    show = show_from_label(label)
    out = [show] if show else []
    words = show.split(" ")
    m = _GLUED_REGION_RE.match(words[-1]) if show else None
    if m:
        from discrip.naming import title_case
        out.append(" ".join([*words[:-1], title_case(m.group("name"))]))
    return out


def known_show(label: str, api_key: str = "", cfg=None, fetch: Callable | None = None) -> str:
    """The show's name as TMDB (or IMDb) writes it, trying each reading of the label
    (show_variants); the label's own reading when neither knows any of them."""
    from discrip.lookup import _langs
    from discrip.imdb import other_numbers
    variants, langs = show_variants(label), _langs(cfg)
    for v in (*variants, *(other_numbers(variants[0]) if variants else [])):   # 'Two Broke Girls' is 2 Broke Girls
        found = _tmdb_show_match(api_key, v, fetch, langs)
        if found:
            if v != variants[0]:
                log.info("The disc name %r is the show %r (TMDB)", label, found)
            return found
    for v in variants:                  # a label of initials: 'HIMYM' is How I Met Your Mother
        found = _tmdb_initials_match(api_key, v, fetch)
        if found:
            log.info("The disc name %r is the show %r (its initials, TMDB)", label, found)
            return found
    if cfg is not None and getattr(cfg, "imdb", None) and cfg.imdb.enabled:
        from discrip import imdb
        for v in variants:
            hits = imdb.search(cfg.cache_dir, v, "tv")
            if hits:
                if v != variants[0]:
                    log.info("The disc name %r is the show %r (IMDb)", label, hits[0].title)
                return hits[0].title
    return variants[0] if variants else ""


def same_show(a: str, b: str, the: bool = True) -> bool:
    """'Kyle XY' and 'KyleXY' (labels differ from disc to disc) are the same show, and so are 'Himym'
    and 'How I Met Your Mother' (a label of the show's initials, 4 letters or more), and 'Tudors' and
    'The Tudors' (not with the=False)."""
    def key(s):
        return re.sub(r"[\W_]+", "", s or "").lower()

    def bare(s):
        return key(re.sub(r"^\W*the[\W_]+", "", s or "", flags=re.IGNORECASE))
    if not key(a):
        return False
    if key(a) == key(b) or the and key(b) and (bare(a) == key(b) or key(a) == bare(b)):
        return True
    from discrip.imdb import initials, same_title
    if same_title(a, b):                    # '2 Broke Girls' and 'Two Broke Girls'
        return True
    for short, long in ((a, b), (b, a)):
        letters = (short or "").strip().upper()
        if len(letters) >= 4 and letters.isalpha() and " " in (long or "").strip() and letters in initials(long):
            return True
    return False


def tmdb_kind(api_key: str, query: str, fetch: Callable | None = None) -> str:
    """Is `query` a movie or a TV show on TMDB? "tv", "movie", or "" when it can't tell. An exact
    name match wins; otherwise the more popular top result. Never raises."""
    if not api_key or not query:
        return ""
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    from discrip.imdb import same_title
    best = {}
    for kind, name_key in (("movie", "title"), ("tv", "name")):
        q = urllib.parse.urlencode({**key_param, "query": query})
        try:
            results = json.loads(fetch(f"{TMDB_API}/search/{kind}?{q}", None, headers, 10)).get("results") or []
        except Exception as exc:  # noqa: BLE001 - optional, never fatal
            log.info("TMDB %s search failed: %s", kind, exc)
            return ""
        exact = [r for r in results if same_title(query, r.get(name_key) or "")]
        top = (exact or results[:1])
        if top:
            best[kind] = (bool(exact), float(top[0].get("popularity") or 0))
    if not best:
        return ""
    return max(best, key=lambda k: best[k])


def name_kind(label: str, api_key: str = "", fetch: Callable | None = None) -> tuple[str, str]:
    """(kind, reason) from the disc's name: "tv" when the label names a season ('..._S1_...'),
    else TMDB's answer for the name; ("", "") when unknown."""
    if label_season(label) is not None:
        return "tv", f"the disc name {label!r} names a season"
    from discrip.naming import clean_label
    # the whole name first ("Breaking Dawn Pt2" is a movie, "Breaking Dawn" a TV show), then without
    # the part/volume words
    for query in dict.fromkeys(q for q in (_part_word(clean_label(label)), *show_variants(label)) if q):
        kind = tmdb_kind(api_key, query, fetch)
        if kind:
            return kind, f"TMDB: {query!r} is a {'TV show' if kind == 'tv' else 'movie'}"
    return "", ""


def _part_word(name: str) -> str:
    """'Breaking Dawn Pt2' -> 'Breaking Dawn Part 2', the way TMDB writes it."""
    return re.sub(r"\b(?:P|PT|PART)[\s.]?(\d+)\b", r"Part \1", name, flags=re.IGNORECASE)


# --------------------------------------------------------------------------- sessions

@dataclass
class Session:
    show: str
    season: int
    next_episode: int = 1
    year: int | None = None
    discs: dict = field(default_factory=dict)            # disc key -> {"label", "episodes": [...], "when"}
    episode_titles: dict = field(default_factory=dict)   # "3" -> "Episode title" (TMDB)
    tmdb_id: int | None = None
    imdb_id: str = ""                                    # "tt0411008": in the show's folder name, beside TMDB's
    made: int | None = None                              # the year its discs were made (none of the show is newer)
    episode_runtimes: list = field(default_factory=list)  # minutes of each episode of the season (TMDB)
    pending_review: list = field(default_factory=list)   # discs ripped in watch mode, naming not final
    track_choices: dict = field(default_factory=dict)    # track layout -> {"audio": [...], "subtitles": [...]}
    original_language: str = ""                          # the show's original language (TMDB, ISO 639-2)
    original_title: str = ""                             # the show's title in that language (TMDB)
    box_discs: int = 0                                   # discs in the box set (TheDiscDB), 0 = unknown
    titles_source: str = ""                              # where episode_titles came from: "imdb" | "imdb-english" | "tmdb"
    language_answer: list | None = None                  # "other languages?" answered for the show ([] = no)

    def box_progress(self) -> str:
        """'Box set: discs 1, 2 of 6 ripped — still to rip: 3, 4, 5, 6' ('' when unknown)."""
        if not self.box_discs:
            return ""
        done = sorted({d["disc"] for d in self.discs.values() if d.get("disc")})
        left = [n for n in range(1, self.box_discs + 1) if n not in done]
        text = f"Box set: disc{'s' if len(done) != 1 else ''} {', '.join(map(str, done)) or 'none'} of {self.box_discs} ripped"
        return text + (f" — still to rip: {', '.join(map(str, left))}" if left else " — complete")

    @property
    def file_name(self) -> str:
        return f"{safe_name(self.show)}-S{self.season:02d}.json"

    def has_disc(self, key: str) -> bool:
        return key in self.discs and not self.discs[key].get("forgotten")

    def forget_disc(self, key: str) -> int | None:
        """Forget what was ripped from this disc (Forget this disc): the next time it goes in it is
        planned afresh, numbered from where it started before. Returns that first episode (or None)."""
        disc = self.discs.get(key)
        if disc is None or disc.get("forgotten"):
            return None
        eps = disc.get("episodes") or []
        first = min(eps) if eps else None
        self.discs[key] = {"label": disc.get("label", ""), "forgotten": True, "first": first,
                           "when": time.strftime("%Y-%m-%d %H:%M")}
        return first

    def forgotten_first(self, key: str) -> int | None:
        """The episode a forgotten disc started at, to number it from there again."""
        disc = self.discs.get(key) or {}
        return disc.get("first") if disc.get("forgotten") else None

    def record_disc(self, key: str, label: str, episodes: list[int], disc_index: int = 0) -> None:
        self.discs[key] = {"label": label, "episodes": sorted(episodes), "when": time.strftime("%Y-%m-%d %H:%M")}
        if disc_index:
            self.discs[key]["disc"] = disc_index
        if episodes:
            self.next_episode = max(self.next_episode, max(episodes) + 1)


ARCHIVE_DAYS = 14                      # a season not touched for this long, and not the current one, is put away
_archive_read: dict = {}               # the archive as last read, so it is only read again when it has changed


class SessionStore:
    """sessions/<Show>-S<season>.json, plus sessions/active.json naming the current one."""

    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir) / "sessions"

    def _write(self, path: Path, data: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    def load(self, file_name: str) -> Session | None:
        try:
            return Session(**json.loads((self.dir / file_name).read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            pass
        try:
            put_away = self._archived().get(file_name)
            return Session(**put_away) if put_away else None
        except TypeError:
            return None

    def save(self, session: Session) -> None:
        self._write(self.dir / session.file_name, asdict(session))
        self._take_out(session.file_name)

    # -- the seasons put away: one file for all of them, read as one, instead of a file each
    ARCHIVE = "archive.json"

    def _archived(self) -> dict[str, dict]:
        path = self.dir / self.ARCHIVE
        try:
            stamp = path.stat()
            key = (str(path), stamp.st_mtime_ns, stamp.st_size)
            if _archive_read.get("key") != key:
                data = json.loads(path.read_text(encoding="utf-8"))
                _archive_read.update(key=key, text=json.dumps(data if isinstance(data, dict) else {}))
            return json.loads(_archive_read["text"])
        except (OSError, ValueError):
            return {}

    def _take_out(self, file_name: str) -> None:
        """The season is used again (or gone): it has its own file."""
        put_away = self._archived()
        if put_away.pop(file_name, None) is not None:
            self._write(self.dir / self.ARCHIVE, put_away)

    def put_away(self, days: float = ARCHIVE_DAYS) -> int:
        """Seasons that ended and weren't touched for `days` go into the archive. Returns how many."""
        now = self.active()
        put_away, moved = self._archived(), []
        if not put_away and (self.dir / self.ARCHIVE).exists() and (self.dir / self.ARCHIVE).stat().st_size > 4:
            return 0                                     # it can't be read: never write over it
        for p in self.dir.glob("*-S*.json"):
            try:
                if (now and p.name == now.file_name) or time.time() - p.stat().st_mtime < days * 86400:
                    continue
                data = json.loads(p.read_text(encoding="utf-8"))
                if Session(**data).file_name != p.name:
                    continue
            except (OSError, ValueError, TypeError):
                continue
            put_away[p.name] = data
            moved.append(p)
        if moved:
            self._write(self.dir / self.ARCHIVE, put_away)
            if set(self._archived()) >= {p.name for p in moved}:           # safely in: the single files go
                for p in moved:
                    p.unlink(missing_ok=True)
        return len(moved)

    def start(self, show: str, season: int, first_episode: int | None = None, year: int | None = None) -> Session:
        s = self.load(Session(show, season).file_name) or Session(show, season, year=year)
        if first_episode is not None:
            s.next_episode = first_episode
        self.save(s)
        self._write(self.dir / "active.json", {"file": s.file_name})
        return s

    def active(self) -> Session | None:
        try:
            name = json.loads((self.dir / "active.json").read_text(encoding="utf-8"))["file"]
        except (OSError, ValueError, KeyError):
            return None
        return self.load(name)

    def end(self) -> Session | None:
        s = self.active()
        (self.dir / "active.json").unlink(missing_ok=True)
        return s

    def back_to(self, session: Session | None) -> None:
        """You cancelled a disc that had begun a series of its own: that empty one goes, and the series you were
        ripping before it goes on."""
        begun = self.active()
        if begun is None or begun.discs or (session and begun.file_name == session.file_name):
            return
        self.end()
        (self.dir / begun.file_name).unlink(missing_ok=True)
        if session is not None:
            self._write(self.dir / "active.json", {"file": session.file_name})
            log.info("'%s' season %d goes on", session.show, session.season)

    def rename(self, session: Session, show: str, season: int) -> Session:
        """Give a session a new show name and/or season (moves its file, keeps it active)."""
        was_active = (a := self.active()) is not None and a.file_name == session.file_name
        old_file = self.dir / session.file_name
        new_file = self.dir / Session(show, season).file_name
        if new_file != old_file and (new_file.exists() or new_file.name in self._archived()):
            raise ValueError(f"A session for {show} season {season} already exists; end this one and start "
                             f"that one instead")
        session.show, session.season = show, season
        self.save(session)
        if old_file != new_file:
            old_file.unlink(missing_ok=True)
            self._take_out(old_file.name)
        if was_active:
            self._write(self.dir / "active.json", {"file": session.file_name})
        return session

    def all(self) -> list[Session]:
        names = {p.name for p in self.dir.glob("*-S*.json")}
        out = {n: s for n in names if (s := self.load(n))}
        for n, data in self._archived().items():
            try:
                out.setdefault(n, Session(**data))
            except TypeError:
                pass
        return [out[n] for n in sorted(out)]


# --------------------------------------------------------------------------- episode planning

@dataclass
class EpisodePlan:
    title: Title
    include: bool
    season: int
    episode: int | None = None
    episode_title: str = ""
    # episode | extra | cut (another version of an episode: its number, and the version last in its title)
    # | film (a film in a series box: named and filed as a movie)
    kind: str = "episode"
    note: str = ""            # why skipped / where the numbers came from
    title_from: str = ""      # thediscdb | imdb | tmdb | user | known (remembered, to be looked up again) ("" = none yet)
    episode_last: int | None = None   # a file holding two (or more) episodes: S01E01-E02
    # a film's name looked up before the review (pipeline.note_film_names): you confirm it after it
    suggested: str = ""
    suggest_ok: bool = False          # TMDB and IMDb agree on it
    looked_up: bool = False
    whole_show: bool = False          # an extra of the whole show, not of its season only
    added: int = 0                    # added by you while the disc ripped: 1 = the first one (addtitles)

    @property
    def code(self) -> str:
        if self.kind in ("extra", "film"):
            return self.kind
        if self.episode is None:
            return f"S{self.season:02d}E??"
        last = f"-E{self.episode_last:02d}" if self.episode_last and self.episode_last > self.episode else ""
        return f"S{self.season:02d}E{self.episode:02d}{last}"

    @property
    def numbers(self) -> list[int]:
        """Every episode number this file covers."""
        if self.episode is None:
            return []
        return list(range(self.episode, max(self.episode, self.episode_last or self.episode) + 1))


def covered(plans: list["EpisodePlan"]) -> list[int]:
    """All episode numbers of the ticked episodes (double episodes count twice)."""
    eps = [p for p in plans if p.include and p.kind == "episode"]
    if any(p.season for p in eps):                # a special (season 0) has no place among them
        eps = [p for p in eps if p.season]
    return sorted(n for p in eps for n in p.numbers)


def titled_discs(session) -> bool:
    """Some disc of this season has been ripped."""
    return any(d.get("episodes") for d in session.discs.values())


def _playlist_order(t: Title):
    m = re.search(r"(\d+)", t.source_file or "")
    return (int(m.group(1)) if m else 10**9, t.id)


def plan_episodes(info: DiscInfo, sc: SeriesConfig, season: int, first_episode: int,
                  db: DbDisc | None = None, parts: dict | None = None) -> tuple[list[EpisodePlan], str]:
    """Returns (plans for every title worth showing, source 'thediscdb' | 'heuristic').
    parts: {title id: [playlist.TitlePart]} for titles that hold several episodes; those are
    planned piece by piece instead."""
    plans, source = _plan_titles(info, sc, season, first_episode, db)
    if parts:
        plans = _expand_parts(plans, parts, sc, season, first_episode, source)
    check_lengths(plans)
    return plans, source


LENGTH_CHECK = 0.20          # an episode this much longer/shorter than the disc's usual one gets a note


def usual_length(plans: list[EpisodePlan]) -> int:
    """The usual length of one episode on the disc (the middle one of the single episodes), 0 when
    there are fewer than three to go by."""
    singles = sorted(full_length(p.title) for p in plans
                     if p.include and p.kind == "episode" and len(p.numbers) <= 1)
    return singles[len(singles) // 2] if len(singles) >= 3 else 0


def check_lengths(plans: list[EpisodePlan]) -> list[EpisodePlan]:
    """Note every ticked episode whose length is more than 20% off the disc's usual episode
    (a file holding two episodes against twice that), so you look at it in the review. Only a
    note: nothing is unticked, nothing renumbered. Returns the noted plans."""
    each = usual_length(plans)
    if not each:
        return []
    odd = []
    for p in plans:
        if not (p.include and p.kind == "episode"):
            continue
        count = max(1, len(p.numbers))
        want = each * count
        off = (full_length(p.title) - want) / want
        if abs(off) > LENGTH_CHECK:
            what = "longer" if off > 0 else "shorter"
            text = (f"check: {full_length(p.title) / 60:.0f} min, {abs(off):.0%} {what} than "
                    f"{'two episodes' if count == 2 else 'the others'} (~{want / 60:.0f} min)")
            if count == 1 and DOUBLE_LENGTH[0] * each <= full_length(p.title) <= DOUBLE_LENGTH[1] * each:
                text += "; two episodes? type 1-2"
            p.note = f"{p.note}; {text}" if p.note else text
            odd.append(p)
            log.info("Title %d: %s", p.title.id, text)
    return odd


NOT_EPISODE = 0.35          # no episode lengths known: a title this much shorter than the others isn't one
RUNTIME_MATCH = 4 * 60      # a title within 4 minutes of a real episode's length is an episode
PAIR_MATCH = 5 * 60         # ...or within 5 minutes of two episodes in a row together


def odd_chapters(p, eps) -> str:
    """Why `p` has the wrong number of chapters for an episode of this disc ('13 chapters; the other
    episodes have 6'), or '' when it fits (or there are too few episodes with chapters to say). A
    bonus feature of an episode's length (Heroes season 3: 46 min, 13 chapters) gives itself away."""
    chapters = lambda e: getattr(e.title, "chapters", 0) or 0
    others = sorted(chapters(e) for e in eps if e is not p and chapters(e) > 0)
    c = chapters(p)
    if len(others) < 3 or not c:
        return ""
    usual = others[len(others) // 2]
    if abs(c - usual) <= max(3, usual * 0.5):
        return ""
    return f"{c} chapters; the other episodes have {usual}"


LENGTH_MATCH = 10           # seconds: the same episode on two releases is this close (or PAL-fast)
PAL_SPEEDUP = 25 / 23.976   # a PAL disc plays film 4% fast: a 44:00 episode is 42:12 there


def same_episode_length(a: int, b: int) -> bool:
    """`a` (this disc) is the length of `b` (another release): the same, or PAL-fast either way."""
    return any(abs(a - x) <= LENGTH_MATCH for x in (b, b / PAL_SPEEDUP, b * PAL_SPEEDUP))


def first_by_lengths(plans: list[EpisodePlan], lengths: dict, season: int) -> int | None:
    """The episode this disc starts at, found by its titles' lengths in another release's episode
    list (TheDiscDB: {(season, episode): [seconds]}): the one place in the season where the disc's
    episodes, in order, are each as long as the episodes there. None when no place fits, or more
    than one does (two episodes alike), or the disc has fewer than two episodes to go by."""
    eps = [p for p in plans if p.include and p.kind == "episode" and not p.episode_last]
    if len(eps) < 2 or len(eps) != len([p for p in plans if p.include and p.kind == "episode"]):
        return None
    numbers = sorted(e for s, e in lengths if s == season)
    if not numbers:
        return None
    fits = []
    for start in range(1, max(numbers) + 2 - len(eps)):
        if all(any(same_episode_length(full_length(p.title), x) for x in lengths.get((season, start + i), []))
               for i, p in enumerate(eps)):
            fits.append(start)
    return fits[0] if len(fits) == 1 else None


def guess_season(api_key: str, show: str, titles: list[int], lengths: dict | None = None,
                 fetch: Callable | None = None) -> tuple[int, int, str] | None:
    """(season, first episode, whose lengths) for a disc whose name doesn't say its season: the one place in
    the whole show where the episodes are as long as the disc's `titles` (seconds, in disc order). `lengths`:
    TheDiscDB's list, to the second; else TMDB's, whole minutes, which have to differ enough between the
    seasons to tell. None when it can't be told. Never raises."""
    from concurrent.futures.thread import ThreadPoolExecutor        # not from concurrent.futures: see sublang._ocr
    if len(titles) < 2:
        return None
    hits = []
    for season, start in sorted(lengths or {}):
        if season and all(any(same_episode_length(d, x) for x in lengths.get((season, start + i), []))
                          for i, d in enumerate(titles)):
            hits.append((season, start))
    if len(hits) == 1:
        return (*hits[0], "TheDiscDB")
    if not api_key:
        return None
    headers, key_param = _tmdb_auth(api_key)
    q = urllib.parse.urlencode(key_param)

    def get(path):
        return json.loads((fetch or _urllib_fetch)(f"{TMDB_API}/tv/{path}" + (f"?{q}" if q else ""), None, headers, 10))
    try:
        found = tmdb_search(api_key, "tv", show, None, fetch)
        if not found:
            return None
        numbers = [s["season_number"] for s in get(found["id"]).get("seasons") or [] if s.get("season_number")]
        if len(numbers) < 2:
            return None
        with ThreadPoolExecutor(6) as pool:
            seasons = list(pool.map(lambda n: get(f"{found['id']}/season/{n}").get("episodes") or [], numbers))
    except Exception as exc:  # noqa: BLE001 - only a suggestion
        log.info("Which season: TMDB didn't answer (%s)", exc)
        return None
    best: dict[int, tuple[float, int]] = {}          # season -> (minutes off for each episode, first episode)
    for n, episodes in zip(numbers, seasons):
        minutes = [int(e.get("runtime") or 0) for e in episodes]
        for i in range(len(minutes) - len(titles) + 1):
            here = minutes[i:i + len(titles)]
            if all(here):
                off = sum(abs(m - d / 60) for m, d in zip(here, titles)) / len(titles)
                best[n] = min(best.get(n, (99.0, 0)), (off, int(episodes[i].get("episode_number") or i + 1)))
    ranked = sorted((off, n, first) for n, (off, first) in best.items())
    if not ranked or ranked[0][0] > SEASON_FIT or (len(ranked) > 1 and ranked[1][0] < ranked[0][0] + SEASON_CLEAR):
        return None
    return ranked[0][1], ranked[0][2], "TMDB"


SEASON_FIT, SEASON_CLEAR = 1.5, 1.0       # minutes an episode: a season fits, and how much better than the next
SAME_CUT = 2                # seconds: an episode this close to a listed length is that very episode


def match_among_extras(plans: list[EpisodePlan], lengths: dict, season: int, first: int, count: int,
                       rip_extras: bool = False) -> list[EpisodePlan]:
    """The disc's episodes picked out from among its bonus material by TheDiscDB's lengths: titles, in
    disc order, that are to the second as long as episodes `first`, `first` + 1, ... Lost's last disc of
    season 1 holds 24 and 25 between documentaries of 73, 50 and 63 minutes. Everything else becomes an
    extra. [] (and nothing changed) unless it is sure: two episodes or more, or the season's last one;
    and what is left over is no episode either, because the list is complete (it holds the `count`
    episodes TMDB knows, or more) and ends here, or because nothing left is of an episode's length."""
    eps = [p for p in plans if p.include and p.kind == "episode"]
    numbers = sorted(e for s, e in lengths if s == season)
    if any(p.episode_last for p in eps) or first not in numbers:
        return []
    n, found = first, []
    for p in eps:
        if any(abs(full_length(p.title) - x) <= SAME_CUT for x in lengths.get((season, n), [])):
            found.append(p)
            n += 1
    ends = bool(count) and numbers == list(range(1, len(numbers) + 1)) and len(numbers) >= count \
        and n == len(numbers) + 1
    if not found or (len(found) < 2 and not ends):
        return []
    rest = [p for p in eps if not any(p is q for q in found)]
    usual = sorted(full_length(p.title) for p in found)[len(found) // 2]
    if not ends and any(abs(full_length(p.title) - usual) <= LENGTH_CHECK * usual for p in rest):
        return []
    for p in rest:
        _not_an_episode(p, f"{full_length(p.title) / 60:.0f} min; the disc's episodes were found by their exact "
                           "lengths on TheDiscDB, and this isn't one of them", rip_extras)
    for i, p in enumerate(found):
        p.episode, p.episode_last = first + i, None
        p.note = "exactly as long as this episode on TheDiscDB"
    return found


def _not_an_episode(p: EpisodePlan, why: str, rip_extras: bool) -> None:
    p.kind, p.include = "extra", rip_extras
    p.episode = p.episode_last = None
    p.episode_title, p.title_from = "", ""
    p.note = f"possible episode: {why}; tick it as an episode if it is one"
    log.info("Title %d: not counted as an episode (%s)", p.title.id, p.note)


_HALF_RE = re.compile(r"^(?P<base>.*?)(?P<open>\s*\(|[\s,:-]+part\s+)(?P<n>\d+)(?P<close>\)?)$", re.IGNORECASE)


def part_names(title: str) -> tuple[str, str]:
    """The names of the two halves of an episode listed as one: 'Exodus (2)' -> 'Exodus (2)', 'Exodus (3)';
    'The End' -> 'The End (1)', 'The End (2)' (as TheTVDB writes them)."""
    if not title:
        return "", ""
    m = _HALF_RE.match(title)
    if m:
        return title, f"{m['base']}{m['open']}{int(m['n']) + 1}{m['close']}"
    return f"{title} (1)", f"{title} (2)"


def _typical(minutes: list) -> float:
    known = sorted(m for m in minutes if m)
    return known[len(known) // 2] if len(known) >= 3 else 0


DOUBLE_LISTED = 1.6         # a listed episode this many times the usual length is two shown as one


def _halve_listed(session: Session, n: int) -> None:
    """Episode n of the season's list is two episodes: the list gets one more, and those after it move up."""
    minutes, titles = list(session.episode_runtimes), session.episode_titles
    if titled_episodes(session) <= len(minutes):       # IMDb may well list the two apart already
        moved = {str(int(k) + 1) if str(k).isdigit() and int(k) > n else str(k): v for k, v in titles.items()}
        if str(n) in titles:
            moved[str(n)], moved[str(n + 1)] = part_names(titles[str(n)])
        session.episode_titles = moved
    whole = int(minutes[n - 1])
    session.episode_runtimes = [*minutes[:n - 1], whole - whole // 2, whole // 2, *minutes[n:]]
    log.info("%s season %d: episode %d is listed as one of %d min, but the discs have it as two: the season has "
             "%d episodes", session.show, session.season, n, whole, len(session.episode_runtimes))


def fit_to_discs(session: Session, plans: list[EpisodePlan], lengths: dict | None = None) -> bool:
    """The discs say how many episodes a season has, not the online list. TMDB lists Lost's season 1 as 24
    episodes, the last of 87 minutes; the discs hold that one as two of 43, so there are 25. Shown by
    another release's lengths (TheDiscDB), or by this disc: two titles in a row that are half of it each,
    and none that is all of it. True when the season's list was changed."""
    changed, n = False, 1
    typical = _typical(session.episode_runtimes)
    eps = [p for p in plans if p.include and p.kind == "episode"]
    whole_titles = [full_length(p.title) for p in plans if "play all" not in (p.note or "")]

    def halves(a: float, b: float, whole: float) -> bool:
        return abs(a - whole / 2) <= RUNTIME_MATCH and abs(b - whole / 2) <= RUNTIME_MATCH \
            and abs(a + b - whole) <= PAIR_MATCH

    while typical and n <= len(session.episode_runtimes):
        whole = int(session.episode_runtimes[n - 1] or 0) * 60
        if whole >= DOUBLE_LISTED * typical * 60:
            here, after = ((lengths or {}).get((session.season, k), []) for k in (n, n + 1))
            if here:
                two = any(halves(a, b, whole) for a in here for b in after) \
                    and not any(abs(a - whole) <= PAIR_MATCH for a in here)
            else:
                last = n == len(session.episode_runtimes)     # bonus material may have taken its number
                two = not any(abs(d - whole) <= PAIR_MATCH for d in whole_titles) and any(
                    halves(full_length(a.title), full_length(b.title), whole)
                    and a.episode is not None and (a.episode == n or last and a.episode > n >= first_number(plans, 1))
                    for a, b in zip(eps, eps[1:]))
            if two:
                _halve_listed(session, n)
                changed, n = True, n + 1
        n += 1
    return changed


def left_out_episodes(plans: list[EpisodePlan], runtimes: list[int]) -> list[EpisodePlan]:
    """The safety check against the show's real episode lengths (TMDB, `runtimes` in minutes): titles
    left out as a duplicate or an extra that are as long as one of the season's episodes (within 4
    minutes), and aren't a copy (as long and as big) of a title that is ripped. Each gets a "check:" note for
    the review; returned so the rip can say so. Play-all titles and those already noted as a possible
    episode are left alone."""
    known = [int(m or 0) * 60 for m in runtimes if m]
    if not known:
        return []
    from discrip.titlepick import same_video
    kept = [p.title for p in plans if p.include]
    out = []
    for p in plans:
        note = p.note or ""
        if p.include or "play all" in note or "play-all" in note or note.startswith("possible episode"):
            continue
        d = full_length(p.title)
        if not any(abs(d - k) <= RUNTIME_MATCH for k in known):
            continue
        if note.startswith("skipped: duplicate") and any(same_video(p.title, k) for k in kept):
            continue                                       # a real copy: as long and as big as a ripped title
        p.note = (note + "; " if note else "") + (f"check: {d / 60:.0f} min is an episode's length on TMDB; "
                                                  f"tick it if it is one")
        out.append(p)
    return out


def keep_count(plans: list[EpisodePlan], count: int, dropped: list[EpisodePlan]) -> list[EpisodePlan]:
    """You said the disc has `count` episodes: when the length check left fewer, the titles it
    dropped that come closest to an episode's length go back in (the length check can be wrong;
    your count wins). Returns the titles put back; renumber after."""
    eps = [p for p in plans if p.include and p.kind == "episode"]
    short = count - len(covered(eps))
    if short <= 0:
        return []
    each = usual_length(plans)
    out = [p for p in dropped if p.kind == "extra" and (p.note or "").startswith("possible episode")]
    out = sorted(out, key=lambda p: abs(full_length(p.title) - each) if each else -full_length(p.title))[:short]
    for p in out:
        p.kind, p.include = "episode", True
        p.note = f"you said {count} episodes: kept, though the length check had left it out ({p.note})"
        log.info("Title %d: kept as an episode, because you said the disc has %d", p.title.id, count)
    if len(out) < short:
        log.warning("You said the disc has %d episodes, but only %d were found: no other title on it can be the "
                    "missing one (look at the disc in the review, or rip it in another program)",
                    count, count - short + len(out))
    return out


def one_episode(a: EpisodePlan, b: EpisodePlan, plans: list[EpisodePlan], runtimes: list[int] = ()) \
        -> tuple[bool | None, str]:
    """Are these two titles one episode between them? (yes / no / None = can't tell, and why), from
    their lengths against the disc's usual episode and TMDB's, and where on the disc they are."""
    from discrip.dvdifo import title_set
    clock = lambda s: f"{s // 60}:{s % 60:02d}"                                   # noqa: E731
    da, db = full_length(a.title), full_length(b.title)
    both = da + db
    others = sorted(full_length(p.title) for p in plans if p.include and p.kind == "episode" and len(p.numbers) <= 1
                    and p is not a and p is not b)
    usual = others[len(others) // 2] if others else 0
    n = a.episode or b.episode
    tmdb = int(runtimes[n - 1]) * 60 if n and 0 < n <= len(runtimes) and runtimes[n - 1] else 0
    ref = usual or tmdb
    said = f"title {a.title.id} ({clock(da)}) and title {b.title.id} ({clock(db)}) are {clock(both)} together"
    yardstick = (f"the disc's other episodes run about {clock(usual)}" if usual else "") + \
                ("; " if usual and tmdb else "") + (f"episode {n} runs {tmdb // 60} min on TMDB" if tmdb else "")
    if cut_short(a.title) or cut_short(b.title):
        c = a if cut_short(a.title) else b
        return False, (f"No: title {c.title.id} is already a whole episode of {clock(full_length(c.title))} on the "
                       f"disc, of which MakeMKV reads only the first {clock(c.title.duration)}; the other title "
                       f"isn't its rest")
    sa, sb = title_set(a.title), title_set(b.title)
    if sa is not None and sb is not None and sa != sb:
        far = f"; and they are in different parts of the disc (title sets {sa} and {sb}): an extra often has its own"
    else:
        far = ""
    if not ref:
        return None, f"Can't tell: {said}, and there's no episode length to hold that against{far}"
    if any(abs(d - ref) <= 0.15 * ref for d in (da, db)):
        whole = a if abs(da - ref) <= 0.15 * ref else b
        return False, f"No: title {whole.title.id} alone is an episode's length ({yardstick}){far}"
    if abs(both - ref) <= 0.12 * ref and not far:
        return True, f"Likely one episode: {said}, and {yardstick}"
    if abs(both - ref) <= 0.12 * ref:
        return None, f"Maybe: {said}, which fits ({yardstick}){far}"
    return False, f"No: {said}, but {yardstick}{far}"


def drop_non_episodes(plans: list[EpisodePlan], runtimes: list[int], rip_extras: bool = False) -> list[EpisodePlan]:
    """Check the disc's episodes against the season's episode list, in order (`runtimes`: TMDB's
    length in minutes of episode 1, 2, 3, ... in the order they are numbered; 0 = unknown). The
    title in episode n's place is episode n when its length is within 4 minutes of it; else episodes
    n and n+1 together when it is within 5 minutes of those two (a double episode, "1-2"), and the
    next title is checked against episode n+2. A title that is neither, and not of the disc's usual
    length either, is no episode: an extra noted "possible episode" (tick it in the review if it is
    one). Only two episodes together are ever tried. Without the season's lengths only a title far
    shorter than the others (35%) goes. Numbers you typed stay and the walk goes on after them.
    The episodes get their numbers here. Returns the titles that became extras or double episodes."""
    eps = [p for p in plans if p.include and p.kind == "episode"]
    if not eps:
        return []
    each = usual_length(plans)
    known = [int(m or 0) * 60 for m in runtimes]

    def rt(k):
        return known[k - 1] if 1 <= k <= len(known) else 0

    def to_extra(p, why):
        _not_an_episode(p, why, rip_extras)

    def rest_fits(later, k) -> bool:
        """The titles after this one hold every episode still to come (k to the season's last), each of
        its own length: this one, of another length, is bonus material before them."""
        for q in later:
            if k <= len(known) and rt(k) and abs(full_length(q.title) - rt(k)) <= RUNTIME_MATCH:
                k += 1
        return k > len(known)

    def clean(note):          # the length check's guesses, now settled by the episode list
        return "; ".join(x for x in (note or "").split("; ") if not x.startswith(("check:", "two episodes")))

    changed = []
    if not any(known):
        for p in eps:
            if each and p.title_from != "user" and (full_length(p.title) - each) / each < -NOT_EPISODE:
                to_extra(p, f"{full_length(p.title) / 60:.0f} min, {(each - full_length(p.title)) / each:.0%} shorter "
                            f"than the other episodes (~{each / 60:.0f} min)")
                changed.append(p)
        return changed
    n = first_number(plans, 1)
    for i, p in enumerate(eps):
        if p.title_from == "user" and p.episode is not None:       # typed by you: kept, the walk goes on
            n = (p.episode_last or p.episode) + 1
            continue
        d = full_length(p.title)
        if n > len(known):            # the season has no more episodes: a documentary, not episode 15
            to_extra(p, f"{d / 60:.0f} min; the season has {len(known)} episodes on TMDB and this would be "
                        f"episode {n}")
            changed.append(p)
            continue
        one = rt(n)
        two = one + rt(n + 1) if one and rt(n + 1) else 0
        if one and abs(d - one) <= RUNTIME_MATCH:
            if p.episode_last:
                changed.append(p)
            p.episode, p.episode_last = n, None
            p.note = clean(p.note)
            n += 1
            continue
        if two and abs(d - two) <= PAIR_MATCH:
            if p.episode_last != n + 1 or p.episode != n:
                changed.append(p)
            p.episode, p.episode_last = n, n + 1
            text = f"episodes {n} and {n + 1} together ({two / 60:.0f} min on TMDB)"
            p.note = "; ".join(x for x in (clean(p.note), text) if x)
            log.info("Title %d (%s): %s", p.title.id, fmt_minutes(d), text)
            n += 2
            continue
        usual = bool(each) and abs(d - each * max(1, len(p.numbers))) <= LENGTH_CHECK * each * max(1, len(p.numbers))
        chapters = odd_chapters(p, eps) if one else ""
        if not one or (usual and not chapters and not rest_fits(eps[i + 1:], n)):   # no length to go by, or an ordinary episode's length: it stays
            span = (p.episode_last - p.episode) if p.episode is not None and p.episode_last else 0
            p.episode, p.episode_last = n, (n + span if span else None)
            n += span + 1
            continue
        why = f"{d / 60:.0f} min; episode {n} is {one / 60:.0f} min on TMDB" + \
            (f", episodes {n} and {n + 1} together {two / 60:.0f} min" if two else "") + \
            (f"; {chapters}" if chapters else "")
        to_extra(p, why)
        changed.append(p)
    return changed


def fmt_minutes(seconds: int) -> str:
    return f"{seconds / 60:.0f} min"


def films_disc(db: DbDisc | None) -> bool:
    """A disc of a series box that TheDiscDB knows and that holds no episodes at all: its
    feature-length titles are the show's films (Evangelion: Death(True)² and The End of Evangelion)."""
    if not db or (db.media_type or "").lower() != "series" or not db.titles:
        return False
    return not any((dt.item_type or "").lower() in ("episode", "special") for dt in db.titles)


def _expand_parts(plans: list[EpisodePlan], parts: dict, sc: SeriesConfig, season: int, first_episode: int,
                  source: str) -> list[EpisodePlan]:
    out = []
    for p in plans:
        pieces = parts.get(p.title.id)
        if not pieces:
            out.append(p)
            continue
        src = p.title.source_file or f"title {p.title.id}"      # DVD titles have no playlist file name
        if p.kind == "film":                # several films in one playlist: one file per film
            films = [x for x in pieces if x.duration >= FEATURE_MIN]
            log.info("%s holds %d films (%s); they are ripped once and cut apart", src, len(films),
                     ", ".join(f"{x.duration / 60:.0f} min" for x in films))
            for x in pieces:
                if x in films:
                    out.append(EpisodePlan(x, True, p.season, kind="film", note=f"film: piece {x.index + 1} of {src}"))
                elif x.duration >= MIN_EXTRA_SECONDS:
                    out.append(EpisodePlan(x, sc.rip_extras, p.season, kind="extra",
                                           note=f"piece {x.index + 1} of {src}"))
            continue
        episodes = [x for x in pieces if sc.min_episode_seconds <= x.duration <= sc.max_episode_seconds]
        names = [n.strip() for n in p.episode_title.split(" / ")] if p.title_from == "thediscdb" else []
        if len(names) != len(episodes):
            if len(names) > 1:
                log.info("%s: %d episode names for %d pieces; names left for you to fill in", src, len(names),
                         len(episodes))
            names = []
        log.info("%s holds %d episodes (%s); they are ripped once and cut apart", src, len(episodes),
                 ", ".join(f"{x.duration / 60:.0f} min" for x in episodes))
        k = 0
        for x in pieces:
            if x in episodes:
                out.append(EpisodePlan(x, True, p.season, p.episode + k if p.episode is not None else None,
                                       names[k] if names else "", "episode", f"piece {x.index + 1} of {src}",
                                       "thediscdb" if names else ""))
                k += 1
            elif x.duration >= MIN_EXTRA_SECONDS:
                out.append(EpisodePlan(x, sc.rip_extras, p.season, kind="extra", note=f"piece {x.index + 1} of {src}"))
    if source == "heuristic":
        renumber(out, first_episode)
    else:          # TheDiscDB had no numbers for the pieces: carry on after the numbered ones
        nxt = max([q.episode for q in out if q.kind == "episode" and q.episode is not None], default=first_episode - 1)
        for q in out:
            if q.kind == "episode" and q.episode is None and q.include:
                nxt += 1
                q.episode = nxt
    return out


def specials_as_extras(plans: list[EpisodePlan], sc: SeriesConfig, season: int) -> None:
    """TheDiscDB counts a bonus film as an episode of season 0 (Lost season 6: "New Man in Charge", 12 min, S0E16).
    One far shorter than an episode is an extra of this season. It is ripped, as it was; one of an episode's
    length (a Christmas special) stays an episode."""
    eps = [p for p in plans if p.kind == "episode"]
    usual = sorted(full_length(p.title) for p in eps if p.season)
    if not usual or not season:
        return
    limit = min(sc.min_episode_seconds, 0.6 * usual[len(usual) // 2])
    for p in eps:
        if not p.season and full_length(p.title) < limit:
            p.kind, p.season, p.episode, p.episode_last = "extra", season, None, None
            p.note = "TheDiscDB special: an extra of this season"


def _plan_titles(info: DiscInfo, sc: SeriesConfig, season: int, first_episode: int,
                 db: DbDisc | None) -> tuple[list[EpisodePlan], str]:
    if db:
        mapping = match_db_titles(info, db)
        plans = []
        for t in sorted(info.titles, key=_playlist_order):
            dt = mapping.get(t.id)
            if not dt:
                continue
            kind = dt.item_type.lower()
            dt_season = dt.season if dt.season is not None else (0 if kind == "special" else season)
            if kind in ("episode", "special"):
                # a title holding several episodes ("8-14"): names joined with " / " so that
                # _expand_parts can hand one to each piece
                names = dt.episode_names() if dt.episode_count > 1 else []
                title = " / ".join(names) if names else dt.item_title
                plan = EpisodePlan(t, True, dt_season, dt.episode, title, "episode",
                                   "TheDiscDB special" if dt_season == 0 else "TheDiscDB", "thediscdb" if title else "")
                if dt.episode_count > 1:          # stays one file unless it can be cut (then: _expand_parts)
                    plan.episode_last = dt.episode_last
                plans.append(plan)
            elif kind in ("extra", "other", "deletedscene", "trailer"):
                plans.append(EpisodePlan(t, sc.rip_extras, dt_season, None, dt.item_title, "extra",
                                         "TheDiscDB extra", "thediscdb"))
        if any(p.kind == "episode" for p in plans):
            specials_as_extras(plans, sc, season)
            plans.sort(key=lambda p: (p.kind != "episode", p.season, p.episode or 0, _playlist_order(p.title)))
            return plans, "thediscdb"
        if films_disc(db):
            return _plan_films_disc(info, sc, season, mapping), "thediscdb"
        log.warning("TheDiscDB knows this disc but no episode playlists match; using heuristics")

    play_all = plays_all(info.titles, sc.min_episode_seconds) if sc.min_episode_seconds < 600 \
        else find_play_all(info.titles)
    in_range = [t for t in info.titles if sc.min_episode_seconds <= full_length(t) <= sc.max_episode_seconds]
    dups = duplicates(in_range)
    plans = []
    number = first_episode
    normal = sorted(full_length(t) for t in in_range if t.id not in play_all and t.id not in dups)
    typical = normal[len(normal) // 2] if len(normal) >= 3 else 0
    too_long = [t for t in info.titles if t.duration > sc.max_episode_seconds and t.id not in play_all]
    for t in sorted(info.titles, key=_playlist_order):
        if typical and t.id not in play_all and t.id not in dups and t.duration <= sc.max_episode_seconds \
                and DOUBLE_LENGTH[0] * typical <= t.duration <= DOUBLE_LENGTH[1] * typical:
            plans.append(EpisodePlan(t, True, season, number, note="guess: two episodes (double length)",
                                     episode_last=number + 1))
            number += 2
            continue
        if t.id in play_all:
            plans.append(EpisodePlan(t, False, season, kind="extra", note="skipped: play all"))
        elif t.id in dups:
            plans.append(EpisodePlan(t, False, season, kind="extra", note=f"skipped: duplicate of {dups[t.id]}"))
        elif t.duration > sc.max_episode_seconds and not normal and too_long == [t]:
            # the only real title on the disc (e.g. a DVD with one long title): keep it, never rip nothing
            plans.append(EpisodePlan(t, True, season, number, note="the only title: kept (may hold several episodes)"))
            number += 1
        elif t.duration > sc.max_episode_seconds:
            plans.append(EpisodePlan(t, False, season, kind="extra", note="skipped: too long (play all?)"))
        elif full_length(t) >= sc.min_episode_seconds:
            # MakeMKV may read only the start of an episode (dvdifo): it still holds its number
            plans.append(EpisodePlan(t, True, season, number, note="guess: disc order" + (
                f"; MakeMKV reads only {t.duration // 60} of its {full_length(t) // 60} min" if cut_short(t) else "")))
            number += 1
        elif t.duration >= MIN_EXTRA_SECONDS:
            plans.append(EpisodePlan(t, sc.rip_extras, season, kind="extra", note="extra (short)"))
    return plans, "heuristic"


# --------------------------------------------------------------------------- review edits (CLI + GUI)

def _plan_films_disc(info: DiscInfo, sc: SeriesConfig, season: int, mapping: dict) -> list[EpisodePlan]:
    """No episodes on the disc (TheDiscDB): feature-length titles are films, what TheDiscDB calls
    an extra stays an extra (never an episode), the rest is a short extra."""
    log.info("TheDiscDB lists no episodes on this disc: its feature-length titles are films")
    play_all = find_play_all(info.titles, min_part=FEATURE_MIN)
    dups = duplicates([t for t in info.titles if t.duration >= FEATURE_MIN])
    plans = []
    for t in sorted(info.titles, key=_playlist_order):
        dt = mapping.get(t.id)
        kind = (dt.item_type or "").lower() if dt else ""
        name = dt.item_title if dt else ""
        if t.id in play_all:
            plans.append(EpisodePlan(t, False, season, kind="extra", note="skipped: play all"))
        elif t.id in dups:
            plans.append(EpisodePlan(t, False, season, kind="extra", note=f"skipped: duplicate of {dups[t.id]}"))
        elif t.duration >= FEATURE_MIN and kind in ("", "other", "mainmovie", "movie"):
            plans.append(EpisodePlan(t, True, season, kind="film", note="film (feature length, no episodes on disc)"))
        elif kind:
            plans.append(EpisodePlan(t, sc.rip_extras, season, None, name, "extra", f"TheDiscDB {kind}",
                                     "thediscdb" if name else ""))
        elif t.duration >= MIN_EXTRA_SECONDS:
            plans.append(EpisodePlan(t, sc.rip_extras, season, kind="extra", note="extra (short)"))
    return plans


def included_episodes(plans: list[EpisodePlan]) -> list[EpisodePlan]:
    return [p for p in plans if p.include and p.kind == "episode"]


def renumber(plans: list[EpisodePlan], first_episode: int) -> None:
    """Number the ticked episodes in list order, starting at first_episode."""
    n, season = first_episode, None
    ordinary = any(p.season for p in plans if p.kind == "episode" and p.include)
    for p in plans:
        if p.kind == "episode" and p.include and not p.season and ordinary and p.episode is not None:
            continue                                      # a special among them keeps its own number
        if p.kind == "episode":
            if p.include:
                if season and p.season > season:          # the next season starts on this disc
                    n = 1
                season = p.season
                span = (p.episode_last - p.episode) if p.episode is not None and p.episode_last else 0
                p.episode = n
                p.episode_last = n + span if span else None
                n += span + 1
            else:
                p.episode = None


MAX_SPLIT = 10          # the most episodes the review splits one title into


def can_split(plan: EpisodePlan, count: int = 2) -> bool:
    """A title the review can split into `count` episodes: a whole title (not a piece already) with a
    chapter mark for every cut."""
    from discrip import playlist
    return (plan.kind == "episode" and not isinstance(plan.title, playlist.TitlePart) and 2 <= count <= MAX_SPLIT
            and plan.title.chapters >= count)


def split_most(plan: EpisodePlan) -> int:
    """The most episodes this title can be split into (its chapters, at most MAX_SPLIT); 0 = none."""
    return min(plan.title.chapters, MAX_SPLIT) if can_split(plan) else 0


def split_plan(plans: list[EpisodePlan], plan: EpisodePlan, count: int = 2) -> list[EpisodePlan]:
    """One title as `count` episodes, 2 to MAX_SPLIT (IMDb or TMDB count a double episode as two, or a
    title holds four): it is ripped once and cut at the chapter marks nearest the even cuts. The
    pieces take the title's number and the ones after; episodes numbered after it move up, unless the
    title already held them all (S07E23-E24).
    Returns the pieces; `undo_split` puts the title back."""
    from discrip import playlist
    pieces = playlist.chapter_parts(plan.title, count)
    for t in pieces:
        t.by_you = True
    first = plan.episode
    held = (plan.episode_last - plan.episode + 1) if first is not None and plan.episode_last else 1
    if first is not None and held < count:
        for p in plans:
            if p is not plan and p.kind == "episode" and p.episode is not None and p.episode > first:
                p.episode += count - held
                if p.episode_last:
                    p.episode_last += count - held
    new = []
    for i, t in enumerate(pieces):
        piece = EpisodePlan(t, True, plan.season, None if first is None else first + i,
                            note=f"part {i + 1} of {count}: split by you at the chapter mark nearest the "
                                 f"{'middle' if count == 2 else 'even split'}")
        piece.split_from = plan
        new.append(piece)
    at = plans.index(plan)
    plans[at:at + 1] = new
    log.info("Title %d (%s) is split into %d episodes in the review", plan.title.id,
             plan.title.source_file or plan.code, count)
    return new


def undo_split(plans: list[EpisodePlan], piece: EpisodePlan) -> EpisodePlan | None:
    """Back to one title: the pieces split from it go, the title comes back with its number."""
    whole = getattr(piece, "split_from", None)
    if whole is None:
        return None
    mine = [p for p in plans if getattr(p, "split_from", None) is whole]
    at = plans.index(mine[0])
    for p in mine:
        plans.remove(p)
    plans.insert(at, whole)
    first = whole.episode
    held = (whole.episode_last - whole.episode + 1) if first is not None and whole.episode_last else 1
    if first is not None and held < len(mine):
        for p in plans:
            if p is not whole and p.kind == "episode" and p.episode is not None and p.episode > first + len(mine) - 1:
                p.episode -= len(mine) - held
                if p.episode_last:
                    p.episode_last -= len(mine) - held
    return whole


def first_number(plans: list[EpisodePlan], default: int) -> int:
    eps = [p for p in included_episodes(plans) if p.episode is not None]
    season = min((p.season for p in eps if p.season), default=0)      # two seasons on the disc: the first one's
    nums = [p.episode for p in eps if p.season in (0, season)]
    return min(nums) if nums else default


def toggle(plans: list[EpisodePlan], title_id: int, renumber_from: int | None = None) -> None:
    for p in plans:
        if p.title.id == title_id:
            p.include = not p.include
            if p.include and p.kind == "extra" and p.note.startswith("skipped"):
                p.kind, p.note = "episode", "added by you"
    if renumber_from is not None:
        renumber(plans, renumber_from)


def move(plans: list[EpisodePlan], title_id: int, position: int, renumber_from: int) -> None:
    """Move a title to 1-based position among the plans, then renumber."""
    idx = next(i for i, p in enumerate(plans) if p.title.id == title_id)
    p = plans.pop(idx)
    plans.insert(max(0, min(len(plans), position - 1)), p)
    renumber(plans, renumber_from)


def set_episode(plans: list[EpisodePlan], title_id: int, episode: int, episode_last: int | None = None) -> None:
    """Give one title its own number; nothing else changes. A single number makes it one episode
    (even when DiscRip guessed two: Firefly's 86-minute pilot is S01E01 on the DVD order); give
    `episode_last` for a file holding several (S01E01-E02)."""
    for p in plans:
        if p.title.id == title_id:
            if getattr(p, "was", None) is not None:     # marked as an extra or a cut: that name isn't the episode's
                p.was, p.episode_title, p.title_from, p.note = None, "", "", "added by you"
            p.episode, p.kind, p.include = episode, "episode", True
            p.episode_last = episode_last if episode_last and episode_last > episode else None
            if p.note.startswith("guess: two episodes") and not p.episode_last:
                p.note = "one episode (you said)"


_EP_RANGE_RE = re.compile(r"^\s*(?:S\d+)?E?(\d+)\s*(?:[-–+&]\s*(?:S\d+)?E?(\d+))?\s*$", re.IGNORECASE)


def parse_episode(text: str) -> tuple[int, int | None] | None:
    """'11' -> (11, None), '1-2' / 'E01-E02' / '1+2' -> (1, 2); None when it isn't a number."""
    m = _EP_RANGE_RE.match(text or "")
    if not m:
        return None
    first, last = int(m.group(1)), int(m.group(2)) if m.group(2) else None
    return first, (last if last and last > first else None)


def episode_text(p: EpisodePlan) -> str:
    """The review list's number: '3', or '1-2' for a file holding two episodes."""
    if p.episode is None:
        return ""
    if p.kind == "cut":
        return f"cut of {p.episode}"
    return f"{p.episode}-{p.episode_last}" if p.episode_last and p.episode_last > p.episode else str(p.episode)


def set_title(plans: list[EpisodePlan], title_id: int, text: str) -> None:
    for p in plans:
        if p.title.id == title_id:
            p.episode_title = text.strip()
            p.title_from = "user"


def validate_plan(plans: list[EpisodePlan]) -> list[str]:
    problems = []
    seen: dict[tuple, int] = {}
    for p in included_episodes(plans):
        if p.episode is None:
            problems.append(f"title {p.title.id} has no episode number")
            continue
        for number in p.numbers:
            key = (p.season, number)
            if key in seen:
                problems.append(f"titles {seen[key]} and {p.title.id} both hold S{p.season:02d}E{number:02d}")
            seen[key] = p.title.id
    names: dict[tuple, int] = {}
    for p in plans:                             # two files can't have one name: the second would replace the first
        if p.include and p.kind in ("extra", "cut") and p.episode_title:
            key = (p.kind, None if p.whole_show else p.season, p.episode if p.kind == "cut" else None, p.episode_title.casefold())
            if key in names:
                problems.append(f"titles {names[key]} and {p.title.id} are both called \"{p.episode_title}\"")
            names[key] = p.title.id
    return problems


# what a title really is, when DiscRip took it for something else ------------------------------------

CUT_NAMES = ("Alternative Cut", "Alternative Ending", "Extended Cut", "Director's Cut", "Uncensored", "Broadcast Cut")


def _close_gap(plans: list[EpisodePlan], plan: EpisodePlan) -> list[EpisodePlan]:
    """`plan` is no episode of its own: the episodes numbered on from it move down. Only an unbroken run, and not when
    their names came with the numbers (TheDiscDB, a disc ripped before, typed by you). Returns the moved ones."""
    if plan.kind != "episode" or not plan.include or plan.episode is None:
        return []
    size, after = len(plan.numbers), []
    want = plan.numbers[-1] + 1
    for p in plans[plans.index(plan) + 1:]:
        if p.kind != "episode" or not p.include:
            continue
        if p.season != plan.season or p.episode != want:
            break
        after.append(p)
        want = p.numbers[-1] + 1
    if any(p.title_from in ("user", "thediscdb") for p in after):
        return []
    _shift(after, -size)
    return after


def _shift(plans: list[EpisodePlan], by: int) -> None:
    for p in plans:
        p.episode += by
        if p.episode_last:
            p.episode_last += by


def _remember(plans: list[EpisodePlan], plan: EpisodePlan) -> None:
    """Keep what the title was, so undo_mark can put it back."""
    if getattr(plan, "was", None) is None:
        was = {k: getattr(plan, k) for k in ("kind", "include", "episode", "episode_last", "episode_title",
                                             "title_from", "note", "whole_show")}
        plan.was = (was, _close_gap(plans, plan), len(plan.numbers))


def mark_extra(plans: list[EpisodePlan], plan: EpisodePlan, whole_show: bool = False) -> None:
    """You say this title is a bonus feature: it is ripped into Extras, and the episodes after it move down. A name you
    typed or TheDiscDB gave stays; the name of an episode doesn't, as it isn't that one. whole_show: Jellyfin shows it
    with the show, not only with its season."""
    if plan.kind == "extra" and getattr(plan, "was", None) is not None:       # only where it belongs changes
        plan.whole_show = whole_show
        return
    named = plan.episode_title if plan.title_from in ("user", "thediscdb") and plan.kind != "cut" else ""
    _remember(plans, plan)
    taken = {p.episode_title.casefold() for p in plans if p is not plan and p.kind == "extra"}
    n = 1
    start = "Extra" if whole_show else f"Season {plan.season} extra"
    while (name := f"{start} {n}").casefold() in taken:
        n += 1
    plan.kind, plan.include, plan.episode, plan.episode_last = "extra", True, None, None
    plan.episode_title, plan.title_from, plan.note = named or name, "user", "an extra (you said)"
    plan.whole_show = whole_show


def mark_cut(plans: list[EpisodePlan], plan: EpisodePlan, episode: int, version: str, titles: dict | None = None) -> None:
    """You say this title is another version of `episode` (its number in the list now): "S9.E23 ∙ Last Forever -
    Alternative Cut". Jellyfin 12 shows it as a version of the episode with the same number. titles: {"23": name}."""
    of = next((p for p in included_episodes(plans) if p is not plan and episode in p.numbers), None)
    ahead = episode - of.episode if of else 0
    _remember(plans, plan)
    if of is not None:
        episode = of.episode + ahead            # it moved down when this title gave up its number
    title = (titles or {}).get(str(episode), "") or (of.episode_title if of is not None else "")
    plan.kind, plan.include, plan.episode, plan.episode_last = "cut", True, episode, None
    plan.episode_title = " - ".join(x for x in (title, version.strip() or CUT_NAMES[0]) if x)
    plan.title_from, plan.note = "user", f"another version of episode {episode} (you said)"


def undo_mark(plans: list[EpisodePlan], plan: EpisodePlan) -> None:
    """What the title was before mark_extra or mark_cut comes back, and the episodes after it move up again."""
    if getattr(plan, "was", None) is None:
        return
    was, moved, size = plan.was
    plan.was = None
    for k, v in was.items():
        setattr(plan, k, v)
    _shift([p for p in moved if p.kind == "episode" and p.episode is not None], size)


def likely_cut_of(plans: list[EpisodePlan], plan: EpisodePlan) -> EpisodePlan | None:
    """The episode this title is most likely another version of: the one that plays the same pieces of the disc, else
    the one before it on the disc (an alternative ending comes after the real one), else the first."""
    from discrip.titlepick import CUT_OVERLAP, segment_overlap
    eps = [p for p in included_episodes(plans) if p is not plan and p.episode is not None]
    same = [(segment_overlap(plan.title, p.title) or 0, p) for p in eps]
    best = max(same, key=lambda x: x[0], default=(0, None))
    if best[0] >= CUT_OVERLAP:
        return best[1]
    at = next(i for i, p in enumerate(plans) if p is plan)
    before = [p for p in eps if next(i for i, q in enumerate(plans) if q is p) < at]
    return before[-1] if before else eps[0] if eps else None


# --------------------------------------------------------------------------- naming

IMDB_NAMING = "S{season}.E{episode} ∙ {episode_title}"     # how IMDb writes it: "S1.E1 ∙ Shito, Shuurai"
_SEPARATORS = r"[-∙·•|]"


def episode_name(template: str, show: str, season: int, episode: int, episode_title: str = "",
                 episode_last: int | None = None) -> str:
    """The episode's file name from [series] naming, in whatever style it is written:
    "Show - S01E03 - Title" or IMDb's "S1.E3 ∙ Title". A double episode gets both numbers, in the
    same style ("S01E01-E02", "S1.E1-E2"); with no title the separator before it is dropped."""
    if episode_last and episode_last > episode:
        template = re.sub(r"\{episode(:[^}]*)?\}", r"{episode\1}-E{episode_last\1}", template, count=1)
    s = template.format(show=show, season=season, episode=episode, episode_title=episode_title or "",
                        episode_last=episode_last or episode)
    s = re.sub(rf"(\s*{_SEPARATORS}\s*)+$", "", s.strip())              # "Show - S01E01 - " -> "Show - S01E01"
    return re.sub(rf"\s+({_SEPARATORS})\s+(?:{_SEPARATORS}\s+)+", r" \1 ", s)   # "a - - b" -> "a - b"


_YEAR_END = re.compile(r"\s*\((\d{4})\)$")


def _bare_show(folder_name: str) -> tuple[str, int | None]:
    """'Matador (1978) [tmdbid-1234]' -> ('matador', 1978); 'Matador' -> ('matador', None)."""
    from discrip.naming import strip_id
    name = strip_id(folder_name).strip()
    m = _YEAR_END.search(name)
    return (name[:m.start()] if m else name).strip().casefold(), int(m.group(1)) if m else None


def show_name(folder_name: str) -> str:
    """The show's name from its folder: 'Matador (1978) [tmdbid-1234]' -> 'Matador' (a folder DiscRip
    named with the ids; their year goes too), 'Firefly (2002)' and 'Matador' stay as they are."""
    from discrip.naming import strip_id
    name = strip_id(folder_name).strip()
    if name != folder_name.strip():
        name = _YEAR_END.sub("", name).strip() or name
    return name


def folder_tmdb_id(folder_name: str) -> int | None:
    """4607 of 'Lost (2004) [tmdbid-4607]' (or Plex's '{tmdb-4607}'); None without one."""
    m = re.search(r"[\[{]tmdb(?:id)?[-=](\d+)[\]}]", folder_name, re.I)
    return int(m.group(1)) if m else None


def folder_imdb_id(folder_name: str) -> str:
    """'tt0411008' of 'Lost (2004) [imdbid-tt0411008] [tmdbid-4607]' (or Plex's '{imdb-…}'); "" without one."""
    m = re.search(r"[\[{]imdb(?:id)?[-=](tt\d+)[\]}]", folder_name, re.I)
    return m.group(1).lower() if m else ""


def same_ids(folder_name: str, tmdb_id: int | None, imdb_id: str = "") -> bool:
    """The folder has the show's TMDB id, or (when it has none of TMDB's) its IMDb id."""
    its = folder_tmdb_id(folder_name)
    if its and tmdb_id:
        return its == tmdb_id
    return bool(imdb_id) and folder_imdb_id(folder_name) == imdb_id


def show_dir(cfg: Config, show: str, year: int | None = None, tmdb_id: int | None = None,
             imdb_id: str = "") -> Path:
    """<series_dir>/<Show>: the show's own folder. A new one is named the way Jellyfin finds the show
    surely, 'Lost (2004) [imdbid-tt0411008] [tmdbid-4607]' ([behavior] folder_ids; the year and ids when known). A
    folder the show already has is kept as it is: 'Matador' or 'Matador (1978) [tmdbid-1234]' (not
    one of a namesake from another year)."""
    from discrip.naming import id_tag
    root = Path(cfg.paths.series_dir)
    base = safe_name(show)
    bare, own_year = _bare_show(base)
    year = own_year or year
    try:
        folders = [d for d in root.iterdir() if d.is_dir()]
    except OSError:
        folders = []
    same_id = [d for d in folders if same_ids(d.name, tmdb_id, imdb_id)]
    if same_id:             # the same show, however its name is spelled ("Agents of S.H.I.E.L.D.")
        return sorted(same_id, key=lambda d: (_bare_show(d.name)[0] != bare, not folder_imdb_id(d.name), d.name))[0]
    found = [d for d in folders if _bare_show(d.name)[0] == bare]
    if own_year:            # a name you gave with its year ("Matador (1978)"): only a folder with that year
        found = [d for d in found if _bare_show(d.name)[1] == own_year]
    elif year:
        found = [d for d in found if _bare_show(d.name)[1] in (None, year)]
    if found:
        found.sort(key=lambda d: (d.name != base, _bare_show(d.name)[1] is None, d.name))
        return found[0]
    if cfg.behavior.folder_ids == "none":
        return root / base
    name = base if own_year or not year else f"{base} ({year})"
    return root / (name + id_tag(cfg.behavior.folder_ids, tmdb_id, imdb_id))


def season_dir(cfg: Config, show: str, season: int, year: int | None = None, tmdb_id: int | None = None,
               imdb_id: str = "") -> Path:
    """Where a season's episodes go: the show's folder itself ([series] season_folders = false,
    the default: every episode in one folder named after the show), or its "Season 01" folder."""
    base = show_dir(cfg, show, year, tmdb_id, imdb_id)
    return base / f"Season {season:02d}" if cfg.series.season_folders else base


# --------------------------------------------------------------------------- what's in your library

# S01E04, S1.E4, s01e04-e05, 1x04: the season and episode number(s) in a file name
_FILE_CODE_RE = re.compile(r"(?i)(?<![a-z0-9])(?:s(\d{1,2})\W?e(\d{1,3})(?:\W?e?(\d{1,3}))?|(\d{1,2})x(\d{2,3}))(?!\d)")
_LIBRARY_EXTS = {".mkv", ".mp4", ".m4v", ".webm", ".avi", ".mov", ".ts", ".m2ts"}


def file_episodes(name: str) -> tuple[int, list[int]] | None:
    """'S1.E4 ∙ Shindig.mkv' -> (1, [4]); 'Show S01E01-E02.mkv' -> (1, [1, 2]); None without a code."""
    m = _FILE_CODE_RE.search(name)
    if not m:
        return None
    if m.group(4):
        return int(m.group(4)), [int(m.group(5))]
    first = int(m.group(2))
    last = int(m.group(3)) if m.group(3) and int(m.group(3)) > first else first
    return int(m.group(1)), list(range(first, last + 1))


def file_title(name: str) -> str:
    """'S1.E4 ∙ Shindig.mkv' -> 'Shindig'; '' without a code or a title."""
    m = _FILE_CODE_RE.search(name)
    return name[m.end():].rpartition(".")[0].strip(" ∙-–_.") if m else ""


def library_episodes(cfg: Config, show: str, season: int, year: int | None = None,
                     tmdb_id: int | None = None, imdb_id: str = "") -> set[int]:
    """The episode numbers of a season that are in your library: video files in the show's folder
    (and its season folders) whose names say S01E04, S1.E4 or 1x04. Unfinished encodes don't count."""
    base = show_dir(cfg, show, year, tmdb_id, imdb_id)
    found: set[int] = set()
    try:
        files = [f for f in base.rglob("*") if f.is_file()]
    except OSError:
        return found
    for f in files:
        if f.suffix.lower() not in _LIBRARY_EXTS or ".incomplete." in f.name or ".pending-review" in f.parts:
            continue
        code = file_episodes(f.name)
        if code and code[0] == season:
            found.update(code[1])
    return found


def titled_episodes(session: Session) -> int:
    """The highest episode number with a title. Not how many titles there are: IMDb can list an
    "episode 0" (Heroes season 1: an unaired pilot) next to episodes 1-23."""
    return max([int(k) for k in session.episode_titles if str(k).isdigit() and int(k) >= 1] or [0])


def season_length(session: Session) -> int:
    """How many episodes the season has: TMDB's (or IMDb's) list, else the highest number ripped."""
    ripped = [n for d in session.discs.values() for n in d.get("episodes", [])]
    return max([titled_episodes(session), len(session.episode_runtimes), session.next_episode - 1, *ripped, 0])


def missing_episodes(cfg: Config, session: Session, on_the_way: set[int] | frozenset = frozenset()) -> list[int]:
    """The season's episodes that are neither in your library nor on their way (`on_the_way`: ripped
    and waiting to be encoded). Empty when the season's length isn't known."""
    have = library_episodes(cfg, session.show, session.season, session.year,
                            session.tmdb_id, session.imdb_id) | set(on_the_way)
    return [n for n in range(1, season_length(session) + 1) if n not in have]


def season_complete(cfg: Config, session: Session, on_the_way: set[int] | frozenset = frozenset()) -> bool:
    """Every episode of the season is in your library or on its way. Only when TMDB or IMDb says how
    long the season is: counted from the discs alone, the last disc ripped would always look like the end."""
    if not (titled_episodes(session) or session.episode_runtimes):
        return False
    return not missing_episodes(cfg, session, on_the_way)


def last_disc_warning(session: Session) -> str:
    """The box set's last disc is in: does the season end where TMDB/IMDb says? '' when it does,
    or when the season's length isn't known."""
    known = max(titled_episodes(session), len(session.episode_runtimes))
    if not known:
        return ""
    last = max([n for d in session.discs.values() for n in d.get("episodes", [])] or [0])
    if last < known:
        left = known - last
        return (f"this is the last disc, but it ends at episode {last} and {session.show} season "
                f"{session.season} has {known}: {left} episode{'s' if left != 1 else ''} short")
    if last > known:
        over = last - known
        return (f"this is the last disc, but it ends at episode {last} and {session.show} season "
                f"{session.season} has {known}: {'one episode' if over == 1 else f'{over} episodes'} too many "
                "(a bonus feature or a double episode taken for one?)")
    return ""


def skipped_before(cfg: Config, sessions: list[Session], session: Session, key: str = "",
                   on_the_way: set[int] | frozenset = frozenset(), in_library=None) -> list[tuple[str, str]]:
    """What you skipped for now on the show's other discs and still don't have:
    [("S01E05 Safe", "FIREFLY_D2"), ...]. `key`: the disc in the drive, left out. An episode that came
    into the library since (or is `on_the_way`, in this session's season) isn't in it. in_library(session):
    the season's episodes in your library (looked up when not given)."""
    out = []
    for s in sorted(sessions, key=lambda s: s.season):
        if s.season == session.season and s.show == session.show:
            s = session                                # the one being ripped into: newer than its file
        elif not (same_show(s.show, session.show)
                  and (not s.tmdb_id or not session.tmdb_id or s.tmdb_id == session.tmdb_id)):
            continue
        have = None
        for disc_key, disc in s.discs.items():
            for e in disc.get("skipped") or [] if disc_key != key else []:
                first = e.get("episode")
                if e.get("kind") != "episode" or not first:
                    out.append((e.get("episode_title") or "an extra", disc.get("label", "")))
                    continue
                if have is None:
                    have = set(in_library(s) if in_library else
                               library_episodes(cfg, s.show, s.season, s.year, s.tmdb_id, s.imdb_id))
                    have |= set(on_the_way) if s is session else set()
                numbers = range(first, (e.get("episode_last") or first) + 1)
                if all(n in have for n in numbers):
                    continue
                code = f"S{s.season:02d}" + "-".join(f"E{n:02d}" for n in dict.fromkeys((numbers[0], numbers[-1])))
                title = e.get("episode_title") or s.episode_titles.get(str(first), "")
                out.append((f"{code} {title}".strip(), disc.get("label", "")))
    return out


def skipped_text(skipped: list[tuple[str, str]]) -> str:
    """'S01E05 Safe (on FIREFLY_D2), S01E07 (on FIREFLY_D3)'"""
    return ", ".join(what + (f" (on {disc})" if disc else "") for what, disc in skipped)


def episode_label(session: Session, n: int) -> str:
    """'E04 Shindig' (the title when it's known)."""
    title = session.episode_titles.get(str(n), "")
    return f"E{n:02d} {title}".strip()


def disc_with(session: Session, n: int) -> str:
    """The label of the disc episode n was ripped from in this session ('' when no disc says so)."""
    for d in session.discs.values():
        if n in d.get("episodes", []):
            return d.get("label", "")
    return ""


def staging_dir(cfg: Config, show: str, season: int, year: int | None = None, tmdb_id: int | None = None,
                imdb_id: str = "") -> Path:
    """Where encodes wait while their names wait for 'series review' (one folder per season)."""
    if cfg.series.season_folders:
        return season_dir(cfg, show, season, year, tmdb_id, imdb_id) / ".pending-review"
    return show_dir(cfg, show, year, tmdb_id, imdb_id) / ".pending-review" / f"S{season:02d}"


def episode_path(cfg: Config, show: str, plan: EpisodePlan, ext: str, year: int | None = None,
                 tmdb_id: int | None = None, imdb_id: str = "") -> Path:
    season_dir_ = season_dir(cfg, show, plan.season, year, tmdb_id, imdb_id)
    if plan.kind == "extra":
        name = plan.episode_title or f"{plan.title.source_file or 'title'} {plan.title.id}"
        if plan.whole_show:
            season_dir_ = show_dir(cfg, show, year, tmdb_id, imdb_id)
        elif not cfg.series.season_folders:       # only its season shows it: Jellyfin goes by this folder
            season_dir_ = season_dir_ / f"Season {plan.season:02d}"
        return season_dir_ / "Extras" / f"{safe_name(name)}.{ext}"
    title = plan.episode_title
    if plan.episode_last:                         # a double episode: "Part One & Part Two"
        title = title.replace(" / ", " & ")
    name = episode_name(cfg.series.naming, show, plan.season, plan.episode, title, plan.episode_last)
    return season_dir_ / f"{safe_name(name)}.{ext}"


# --------------------------------------------------------------------------- TMDB (optional)

TMDB_API = "https://api.themoviedb.org/3"


def is_tmdb_token(key: str) -> bool:
    """TMDB's "API Read Access Token" (a long eyJ... token) rather than the 32-character "API Key"."""
    return key.count(".") == 2 and len(key) > 60


LANG_1_TO_2 = {"ja": "jpn", "en": "eng", "da": "dan", "sv": "swe", "no": "nor", "nb": "nor", "de": "ger",
               "fr": "fre", "es": "spa", "it": "ita", "nl": "dut", "fi": "fin", "pl": "pol", "pt": "por",
               "ru": "rus", "ko": "kor", "zh": "chi", "cn": "chi", "is": "ice", "tr": "tur", "hu": "hun",
               "cs": "cze", "el": "gre", "he": "heb", "ar": "ara", "hi": "hin", "th": "tha"}


def tmdb_original_language(api_key: str, kind: str, query: str, year: int | None = None,
                           tmdb_id: int | None = None, fetch: Callable | None = None) -> str:
    """The original language (ISO 639-2, e.g. 'jpn') of a "movie" or "tv" show on TMDB; '' when
    unknown. Never raises."""
    return tmdb_original(api_key, kind, query, year, tmdb_id, fetch)[0]


def tmdb_original(api_key: str, kind: str, query: str, year: int | None = None,
                  tmdb_id: int | None = None, fetch: Callable | None = None) -> tuple[str, str]:
    """(original language as ISO 639-2, original title) of a "movie" or "tv" show on TMDB, e.g.
    ('jpn', '新世紀エヴァンゲリオン'); ('', '') when unknown. Never raises."""
    return tmdb_info(api_key, kind, query, year, tmdb_id, fetch)[:2]


def tmdb_info(api_key: str, kind: str, query: str, year: int | None = None,
              tmdb_id: int | None = None, fetch: Callable | None = None) -> tuple[str, str, int | None]:
    """(original language, original title, TMDB id) of a "movie" or "tv" show; ('', '', None)
    when unknown. Never raises."""
    if not api_key or not (query or tmdb_id):
        return "", "", None
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    try:
        if tmdb_id is None:
            info = tmdb_search(api_key, kind, query, year, fetch)
            if info is None:
                log.info("TMDB: no %s called exactly %r: its original language and title stay unknown",
                         "show" if kind == "tv" else "film", query)
                return "", "", None
        else:
            q = urllib.parse.urlencode(key_param)
            info = json.loads(fetch(f"{TMDB_API}/{kind}/{tmdb_id}" + (f"?{q}" if q else ""), None, headers, 10))
    except Exception as exc:  # noqa: BLE001 - optional, never fatal
        log.info("TMDB original language lookup failed: %s", exc)
        return "", "", None
    lang = (info.get("original_language") or "").lower()
    title = info.get("original_name" if kind == "tv" else "original_title") or ""
    found_id = info.get("id")
    if found_id and kind == "movie":
        _ADULT[int(found_id)] = bool(info.get("adult"))
    return LANG_1_TO_2.get(lang, lang), title, int(found_id) if found_id else None


_ADULT: dict[int, bool] = {}       # TMDB id -> marked "adult" (pornographic), as tmdb_info saw it


def is_adult(tmdb_id: int | None) -> bool:
    """TMDB marks the film "adult" (known once tmdb_info has looked it up)."""
    return bool(tmdb_id) and _ADULT.get(int(tmdb_id), False)


TMDB_IMAGES = "https://image.tmdb.org/t/p/w154"     # small: the Wrong show list
TMDB_POSTERS = "https://image.tmdb.org/t/p/w500"    # the window's posters: sharp up to the largest poster size
POSTER_DAYS = 1             # a saved poster is used this long, then thrown away and fetched again


def poster_fresh(path) -> bool:
    """A saved poster that is still to be used (younger than POSTER_DAYS)."""
    import time as _time
    try:
        return _time.time() - Path(path).stat().st_mtime < POSTER_DAYS * 86400
    except OSError:
        return False


def prune_posters(cache_dir) -> int:
    """Throw away saved posters older than POSTER_DAYS (a wrong one never sticks). Returns how many."""
    gone = 0
    for p in (Path(cache_dir) / "posters").glob("*.jpg"):
        if not poster_fresh(p):
            try:
                p.unlink()
                gone += 1
            except OSError:
                pass
    return gone


def tmdb_poster(api_key: str, kind: str, query: str, year: int | None = None,
                fetch: Callable | None = None) -> bytes:
    """A small poster (JPEG bytes) of a "movie" or "tv" show from TMDB; b"" when there is none.
    Never raises. Only a result of that very name (and year, give or take one, when the year is
    known) counts: no poster is better than another film's (search for "Alien" also finds "Aliens")."""
    if not api_key or not query:
        return b""
    fetch = fetch or _urllib_fetch
    try:
        found = _poster_result(api_key, kind, query, year, fetch)
        path = (found or {}).get("poster_path") or ""
        return fetch(TMDB_POSTERS + path, None, {"User-Agent": USER_AGENT}, 15) if path else b""
    except Exception as exc:  # noqa: BLE001 - a missing poster is fine
        log.debug("TMDB poster lookup failed: %s", exc)
        return b""


def _poster_result(api_key: str, kind: str, query: str, year: int | None, fetch: Callable) -> dict | None:
    """The TMDB search result with a poster that is surely `query` (`year`): see tmdb_poster."""
    found = tmdb_search(api_key, kind, query, year, fetch, need_poster=True)
    if found is None:
        log.info("Poster: TMDB has no %s called exactly %r%s: no poster rather than a wrong one",
                 "show" if kind == "tv" else "film", query, f" ({year})" if year else "")
    return found


def tmdb_search(api_key: str, kind: str, query: str, year: int | None = None, fetch: Callable | None = None,
                need_poster: bool = False, latest: int | None = None) -> dict | None:
    """The TMDB search result that is surely the "movie" or "tv" show `query`: its name (or original
    name) is exactly that, and its year fits (give or take one) when `year` is given. Several of
    that name: the year asked, else the most popular. None when no result has that name (a search
    for "Firefly" also finds "Firefly Wedding" — ホタルの嫁入り — which is never taken for it), except
    when the search gave just one answer. `latest`: the year the disc was made: nothing newer than
    that (and a year of slack) is taken. Raises on network errors."""
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    year_key, date_key = ("first_air_date_year", "first_air_date") if kind == "tv" else ("year", "release_date")
    names = ("name", "original_name") if kind == "tv" else ("title", "original_title")

    def search(with_year: bool) -> list[dict]:
        found = []
        for adult in (False, True) if kind == "movie" else (False,):
            q = urllib.parse.urlencode({**key_param, "query": query, "language": "en-US",
                                        **({year_key: year} if year and with_year else {}),
                                        **({"include_adult": "true"} if adult else {})})
            found = json.loads(fetch(f"{TMDB_API}/search/{kind}?{q}", None, headers, 10)).get("results") or []
            if found:            # an "adult" film (a 1970s Danish sex comedy) only when nothing else is found
                break
        return [r for r in found if r.get("poster_path") or not need_poster]

    def year_ok(r: dict) -> bool:
        y = (r.get(date_key) or "")[:4]
        return not year or not y.isdigit() or abs(int(y) - int(year)) <= 1

    def not_newer(r: dict) -> bool:
        y = (r.get(date_key) or "")[:4]
        return not latest or not y.isdigit() or int(y) <= int(latest) + 1

    results = [r for r in search(True) if not_newer(r)]
    if year and not results:
        results = [r for r in search(False) if not_newer(r)]
    exact = [r for r in results if any(same_show(r.get(n) or "", query, False) for n in names)]
    if kind == "tv" and not exact:          # 'Tudors' is The Tudors, when no show is called just that
        exact = [r for r in results if any(same_show(r.get(n) or "", query) for n in names)]
    fits = [r for r in exact if year_ok(r)]
    if year and fits:
        return fits[0]
    if not year and exact:
        # the most voted for: the 2002 Firefly (thousands of votes), not this year's namesake
        return max(exact, key=lambda r: (float(r.get("vote_count") or 0), float(r.get("popularity") or 0)))
    if len(results) == 1 and year_ok(results[0]):
        return results[0]            # the only answer, and nothing says it is wrong
    return None


OWN_TITLE_LANGS = ("dan",)      # films and shows in these go by their own title; every other one by its English title


def local_name(title: str, original: str, original_language: str, langs=()) -> str:
    """The name a film goes by here: the English one, except that a Danish film keeps its Danish title
    when Danish is one of your languages (`langs`, ISO 639-2: 'I Jomfruens tegn', not TMDB's English
    'Danish Pastries'). Japanese among your languages never makes it 'アキラ': that stays 'Akira'."""
    lang = LANG_1_TO_2.get((original_language or "").lower(), (original_language or "").lower())
    return original if original and lang in OWN_TITLE_LANGS and lang in set(langs or ()) else (title or original)


def latin(text: str) -> bool:
    """True when every letter of `text` is a Latin one (å, é and ø count)."""
    import unicodedata
    return all("LATIN" in unicodedata.name(c, "") for c in text if c.isalpha())


def result_name(api_key: str, kind: str, r: dict, langs=(), fetch: Callable | None = None) -> str:
    """The name (local_name) of a TMDB result. TMDB gives the original title when it has no English one:
    when that isn't in Latin letters, one of its other titles that is (US and British ones first)."""
    names = ("name", "original_name") if kind == "tv" else ("title", "original_title")
    name = local_name(r.get(names[0]) or "", r.get(names[1]) or "", r.get("original_language") or "", langs)
    if latin(name) or not r.get("id"):
        return name
    headers, key_param = _tmdb_auth(api_key)
    try:
        q = urllib.parse.urlencode(key_param)
        data = json.loads((fetch or _urllib_fetch)(f"{TMDB_API}/{kind}/{r['id']}/alternative_titles"
                                                   + (f"?{q}" if q else ""), None, headers, 10))
    except Exception as exc:  # noqa: BLE001 - optional, never fatal
        log.info("TMDB: other titles of %s couldn't be fetched: %s", name, exc)
        return name
    others = [t for t in data.get("results" if kind == "tv" else "titles") or []
              if t.get("title") and latin(t["title"])]
    rank = {"US": 0, "GB": 1}
    others.sort(key=lambda t: rank.get(t.get("iso_3166_1"), 2))
    return others[0]["title"] if others else name


def readable_name(api_key: str, kind: str, name: str, year: int | None = None, langs=(),
                  fetch: Callable | None = None) -> str:
    """`name`, or its English name on TMDB when it is written in other than Latin letters (a name saved
    for the disc earlier, or from TheDiscDB). `name` itself when TMDB has none. Never raises."""
    if not api_key or not name or latin(name):
        return name
    try:
        r = tmdb_search(api_key, kind, name, year, fetch)
        found = result_name(api_key, kind, r, langs, fetch) if r else ""
    except Exception as exc:  # noqa: BLE001 - optional, never fatal
        log.info("TMDB: no English name for %s: %s", name, exc)
        return name
    if not found or not latin(found):
        return name
    log.info("%s is called %s in English", name, found)
    return found


def tmdb_candidates(api_key: str, kind: str, query: str, fetch: Callable | None = None,
                    limit: int = 5, langs=()) -> list[dict]:
    """Every "movie" or "tv" show TMDB finds for `query`, most voted for first, for picking the right
    one by its poster: [{"id", "name", "year", "original", "poster_path", "overview"}]. [] when
    there's no key or no answer. Never raises."""
    if not api_key or not query.strip():
        return []
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    names = ("name", "original_name", "first_air_date") if kind == "tv" else ("title", "original_title", "release_date")
    try:
        found = []
        for adult in (False, True) if kind == "movie" else (False,):     # "adult" films only when nothing else
            q = urllib.parse.urlencode({**key_param, "query": query.strip(), "language": "en-US",
                                        **({"include_adult": "true"} if adult else {})})
            found = json.loads(fetch(f"{TMDB_API}/search/{kind}?{q}", None, headers, 10)).get("results") or []
            if found:
                break
    except Exception as exc:  # noqa: BLE001 - the picker just shows nothing
        log.info("TMDB search failed: %s", exc)
        return []
    found.sort(key=lambda r: (float(r.get("vote_count") or 0), float(r.get("popularity") or 0)), reverse=True)
    out = []
    for r in found[:limit]:
        y = (r.get(names[2]) or "")[:4]
        title, original = r.get(names[0]) or r.get(names[1]) or "", r.get(names[1]) or ""
        name = result_name(api_key, kind, r, langs, fetch)
        out.append({"id": int(r["id"]), "name": name,
                    "year": int(y) if y.isdigit() else None, "original": title if name == original else original,
                    "poster_path": r.get("poster_path") or "", "overview": r.get("overview") or ""})
    return out


IMDB_ID_RE = re.compile(r"\b(tt\d{6,10})\b")


def tmdb_by_imdb(api_key: str, kind: str, imdb_id: str, fetch: Callable | None = None, langs=()) -> list[dict]:
    """The show (or film) with that IMDb number ("tt0303461", or an IMDb link), as tmdb_candidates
    gives it; [] when TMDB doesn't know it. Never raises."""
    m = IMDB_ID_RE.search(imdb_id or "")
    if not api_key or not m:
        return []
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    names = ("name", "original_name", "first_air_date") if kind == "tv" else ("title", "original_title", "release_date")
    try:
        q = urllib.parse.urlencode({**key_param, "external_source": "imdb_id", "language": "en-US"})
        data = json.loads(fetch(f"{TMDB_API}/find/{m.group(1)}?{q}", None, headers, 10))
    except Exception as exc:  # noqa: BLE001
        log.info("TMDB lookup of %s failed: %s", m.group(1), exc)
        return []
    out = []
    for r in data.get("tv_results" if kind == "tv" else "movie_results") or []:
        y = (r.get(names[2]) or "")[:4]
        title, original = r.get(names[0]) or r.get(names[1]) or "", r.get(names[1]) or ""
        name = result_name(api_key, kind, r, langs, fetch)
        out.append({"id": int(r["id"]), "name": name,
                    "year": int(y) if y.isdigit() else None, "original": title if name == original else original,
                    "poster_path": r.get("poster_path") or "", "overview": r.get("overview") or "",
                    "imdb": m.group(1)})
    return out


TMDB_LINK_RE = re.compile(r"(?:themoviedb|tmdb)\.org/(movie|tv)/(\d+)", re.I)


def tmdb_link(text: str) -> tuple[str, int] | None:
    """A link to TMDB's website: "https://www.themoviedb.org/movie/348-alien?language=da" -> ("movie", 348),
    a show's (also one of its seasons or episodes) -> ("tv", its number). None when it isn't one."""
    m = TMDB_LINK_RE.search(text or "")
    return (m.group(1).lower(), int(m.group(2))) if m else None


def tmdb_by_link(api_key: str, link: str, fetch: Callable | None = None, langs=()) -> list[dict]:
    """The film or show a TMDB link points to, as tmdb_candidates gives it (tmdb_link tells which of the
    two it is); [] when TMDB doesn't know it or doesn't answer. Never raises."""
    hit = tmdb_link(link)
    if not api_key or not hit:
        return []
    kind, tmdb_id = hit
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    names = ("name", "original_name", "first_air_date") if kind == "tv" else ("title", "original_title", "release_date")
    try:
        q = urllib.parse.urlencode({**key_param, "language": "en-US"})
        r = json.loads(fetch(f"{TMDB_API}/{kind}/{tmdb_id}?{q}", None, headers, 10))
        name = result_name(api_key, kind, r, langs, fetch)
        y = (r.get(names[2]) or "")[:4]
        title, original = r.get(names[0]) or r.get(names[1]) or "", r.get(names[1]) or ""
        return [{"id": int(r["id"]), "name": name, "year": int(y) if y.isdigit() else None,
                 "original": title if name == original else original,
                 "poster_path": r.get("poster_path") or "", "overview": r.get("overview") or ""}]
    except Exception as exc:  # noqa: BLE001 - the picker just shows nothing
        log.info("TMDB lookup of %s %s failed: %s", kind, tmdb_id, exc)
        return []


def tmdb_imdb_id(api_key: str, kind: str, tmdb_id: int | None, fetch: Callable | None = None) -> str:
    """The IMDb number ("tt0078748") TMDB has for a film or show; "" when it has none. Never raises."""
    if not api_key or not tmdb_id:
        return ""
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    try:
        q = urllib.parse.urlencode(key_param)
        data = json.loads(fetch(f"{TMDB_API}/{kind}/{tmdb_id}/external_ids" + (f"?{q}" if q else ""),
                                None, headers, 10))
    except Exception as exc:  # noqa: BLE001 - optional, never fatal
        log.info("TMDB: the IMDb number of %s %s couldn't be fetched: %s", kind, tmdb_id, exc)
        return ""
    m = IMDB_ID_RE.fullmatch(str(data.get("imdb_id") or ""))
    return m.group(1) if m else ""


def tmdb_image(poster_path: str, fetch: Callable | None = None) -> bytes:
    """A small poster by its TMDB path; b"" when there is none. Never raises."""
    if not poster_path:
        return b""
    try:
        return (fetch or _urllib_fetch)(TMDB_IMAGES + poster_path, None, {"User-Agent": USER_AGENT}, 15)
    except Exception as exc:  # noqa: BLE001
        log.debug("TMDB poster download failed: %s", exc)
        return b""


def _tmdb_auth(api_key: str) -> tuple[dict, dict]:
    """(headers, address parameters) for either kind of TMDB credential."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    api_key = api_key.strip()
    if is_tmdb_token(api_key):          # the long "API Read Access Token": sent as a header
        headers["Authorization"] = f"Bearer {api_key}"
        return headers, {}
    return headers, {"api_key": api_key}  # the short "API Key": sent in the address


def pin_show(session: Session, api_key: str, fetch: Callable | None = None) -> bool:
    """Settle which TMDB show the session is, once, by name and year: a show newer than the discs
    (session.made) is never it — Firefly (2002), not Firefly Wedding (2025). Its year is kept too, so
    the poster is that show's. True when it is known."""
    if session.tmdb_id is not None:
        if session.year is None and api_key:          # known show, year never kept: look it up once
            try:
                headers, key_param = _tmdb_auth(api_key)
                q = urllib.parse.urlencode(key_param)
                info = json.loads((fetch or _urllib_fetch)(f"{TMDB_API}/tv/{session.tmdb_id}" + (f"?{q}" if q else ""),
                                                           None, headers, 10))
                y = (info.get("first_air_date") or "")[:4]
                if y.isdigit():
                    session.year = int(y)
            except Exception as exc:  # noqa: BLE001 - optional
                log.info("TMDB lookup failed: %s", exc)
        return True
    if not api_key:
        return False
    try:
        found = tmdb_search(api_key, "tv", session.show, session.year, fetch, latest=session.made)
    except Exception as exc:  # noqa: BLE001 - optional
        log.info("TMDB lookup failed: %s", exc)
        return False
    if found is None:
        return False
    session.tmdb_id = int(found["id"])
    y = (found.get("first_air_date") or "")[:4]
    if session.year is None and y.isdigit():
        session.year = int(y)
    log.info("TMDB: %s is %s (%s, TMDB %d)%s", session.show, found.get("name") or session.show, y or "year unknown",
             session.tmdb_id, f"; the discs are from {session.made}" if session.made else "")
    return True


def season_runtimes(session: Session, api_key: str, fetch: Callable | None = None) -> list[int]:
    """The length in minutes of each episode of the session's season on TMDB, in the order the
    episodes are numbered (DVD order when the names are in DVD order; 0 = unknown), cached in the
    session; [] when unknown. Never raises."""
    if session.episode_runtimes or not api_key:
        return session.episode_runtimes
    if not pin_show(session, api_key, fetch):
        return []
    if session.titles_source == "tmdb-dvd":
        episodes = tmdb_dvd_episodes(api_key, session, fetch)
        session.episode_runtimes = [int(e.get("runtime") or 0) for e in episodes]
        if any(session.episode_runtimes):
            log.info("TMDB: %s season %d in DVD order: %s min", session.show, session.season,
                     ", ".join(str(m) for m in session.episode_runtimes))
            return session.episode_runtimes
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    try:
        q = urllib.parse.urlencode(key_param)
        url = f"{TMDB_API}/tv/{session.tmdb_id}/season/{session.season}" + (f"?{q}" if q else "")
        episodes = json.loads(fetch(url, None, headers, 10)).get("episodes") or []
    except Exception as exc:  # noqa: BLE001 - optional
        log.info("TMDB episode lengths: %s", exc)
        return []
    session.episode_runtimes = [int(e.get("runtime") or 0) for e in episodes]
    if any(session.episode_runtimes):
        log.info("TMDB: %s season %d: %s min", session.show, session.season,
                 ", ".join(str(m) for m in session.episode_runtimes))
    return session.episode_runtimes


def tmdb_fill_titles(session: Session, api_key: str, fetch: Callable | None = None) -> bool:
    """Look the show up once per session and cache this season's episode titles in it."""
    if not api_key or session.episode_titles:
        return bool(session.episode_titles)
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    try:
        if session.tmdb_id is None:
            found = tmdb_search(api_key, "tv", session.show, session.year, fetch, latest=session.made)
            if found is None:
                log.info("TMDB: no show called %r", session.show)
                return False
            session.tmdb_id = int(found["id"])
        q = urllib.parse.urlencode({**key_param, "language": "en-US"})      # English episode titles
        url = f"{TMDB_API}/tv/{session.tmdb_id}/season/{session.season}?{q}"
        season = json.loads(fetch(url, None, headers, 10))
    except Exception as exc:  # noqa: BLE001 - optional feature, never fatal
        log.warning("TMDB lookup failed: %s", exc)
        return False
    session.episode_titles = {str(e["episode_number"]): e.get("name", "") for e in season.get("episodes", [])
                              if "episode_number" in e}
    log.info("TMDB: %d episode titles for %s season %d", len(session.episode_titles), session.show, session.season)
    return True


TMDB_DVD_ORDER = 3          # TMDB's episode group type for "DVD order"


def tmdb_dvd_titles(api_key: str, session: Session, fetch: Callable | None = None) -> dict[str, str]:
    """{"1": "Serenity", "2": "The Train Job", ...}: this season's episodes in TMDB's DVD order (its
    "DVD Order" episode group), numbered as on the discs. {} when TMDB has no DVD order for the show
    (or its DVD order has no group for this season). Never raises."""
    episodes = tmdb_dvd_episodes(api_key, session, fetch)
    return {str(n): e.get("name", "") for n, e in enumerate(episodes, 1)}


def tmdb_dvd_episodes(api_key: str, session: Session, fetch: Callable | None = None) -> list[dict]:
    """This season's episodes (TMDB episode objects: name, runtime, ...) in TMDB's DVD order; []
    when there is none. Never raises."""
    if not api_key:
        return []
    fetch = fetch or _urllib_fetch
    headers, key_param = _tmdb_auth(api_key)
    try:
        if session.tmdb_id is None:
            found = tmdb_search(api_key, "tv", session.show, session.year, fetch, latest=session.made)
            if found is None:
                return []
            session.tmdb_id = int(found["id"])
        q = urllib.parse.urlencode(key_param)
        groups = json.loads(fetch(f"{TMDB_API}/tv/{session.tmdb_id}/episode_groups" + (f"?{q}" if q else ""),
                                  None, headers, 10)).get("results") or []
        dvd = [g for g in groups if g.get("type") == TMDB_DVD_ORDER]
        if not dvd:
            return []
        q = urllib.parse.urlencode({**key_param, "language": "en-US"})
        data = json.loads(fetch(f"{TMDB_API}/tv/episode_group/{dvd[0]['id']}?{q}", None, headers, 10))
    except Exception as exc:  # noqa: BLE001 - optional, never fatal
        log.info("TMDB DVD order lookup failed: %s", exc)
        return []
    seasons = [g for g in data.get("groups") or [] if g.get("order") == session.season]
    if not seasons:
        return []
    return without_extras(sorted(seasons[0].get("episodes") or [], key=lambda e: e.get("order", 0)))


_EXTRA_RE = re.compile(r"\b(?:on location|behind[ -]the[ -]scenes|(?:the )?making of|featurette|deleted scenes?|"
                       r"gag reel|bloopers?|outtakes)\b", re.IGNORECASE)


def looks_extra(name: str) -> bool:
    """A bonus clip by its name: 'Lost: On Location - Exodus (S1)'."""
    return bool(_EXTRA_RE.search(name or ""))


def without_extras(episodes: list[dict]) -> list[dict]:
    """A season of TMDB's DVD order without the specials that are no episodes: bonus clips, much shorter
    than an episode or called one. TMDB can't list half an episode, so its users put such a clip in the
    place of a two-part finale's second half (Lost seasons 1, 4 and 6): there the double episode before
    it becomes the two episodes it is on the discs. A special of an episode's length stays."""
    typical = _typical([e.get("runtime") for e in episodes if e.get("season_number") != 0])
    out: list[dict] = []
    for e in episodes:
        minutes = e.get("runtime") or 0
        if e.get("season_number") != 0 or not (
                looks_extra(e.get("name", "")) or looks_extra(e.get("overview", ""))
                or minutes and typical and minutes < typical / 2):
            out.append(e)
            continue
        before = out[-1] if out else {}
        whole = before.get("runtime") or 0
        if typical and whole >= DOUBLE_LISTED * typical and before.get("season_number") != 0:
            one, two = part_names(before.get("name", ""))
            out[-1:] = [{**before, "name": one, "runtime": whole - whole // 2},
                        {**before, "name": two, "runtime": whole // 2}]
        log.info("TMDB's DVD order lists %r among the episodes: a bonus clip, not counted", e.get("name", ""))
    return out


def fill_titles(session: Session, cfg, fetch: Callable | None = None) -> bool:
    """This season's episode titles, cached in the session. [series] episode_order = "dvd": TMDB's
    DVD order when TMDB has one (numbered as on the discs). Otherwise IMDb's ([series] episode_titles
    = "imdb", as IMDb writes them), else TMDB's (when TheDiscDB has none, or IMDb doesn't know the show)."""
    if getattr(cfg.series, "episode_order", "aired") == "dvd" and cfg.tmdb.api_key:
        if session.titles_source == "tmdb-dvd" and session.episode_titles \
                and not any(looks_extra(v) for v in session.episode_titles.values()):   # saved by an older DiscRip
            return True
        titles = tmdb_dvd_titles(cfg.tmdb.api_key, session, fetch)
        if titles:
            if titles != session.episode_titles or session.titles_source != "tmdb-dvd":
                session.episode_runtimes = []        # another list's lengths: season_runtimes gets this one's
            session.episode_titles, session.titles_source = titles, "tmdb-dvd"
            log.info("TMDB: %d episode titles for %s season %d in DVD order (episode 1: %r)", len(titles),
                     session.show, session.season, titles.get("1", ""))
            return True
        log.info("TMDB has no DVD order for %s season %d: the episodes are named in the order they aired",
                 session.show, session.season)
        if session.titles_source == "tmdb-dvd":
            session.episode_titles, session.titles_source = {}, ""
    want = cfg.series.episode_titles if cfg.imdb.enabled and cfg.series.episode_titles.startswith("imdb") else ""
    source = session.titles_source or ("tmdb" if session.episode_titles else "")
    if session.episode_titles and (source == want or not want):
        return True
    if want:
        from discrip import imdb
        name, titles = imdb.episode_titles(cfg.cache_dir, session.show, session.season, session.year,
                                           style=imdb.style_for(want))
        if titles:
            session.episode_titles = {str(k): v for k, v in titles.items()}
            session.titles_source = want
            log.info("IMDb: %d episode titles for %s season %d (as IMDb writes them, e.g. %r)", len(titles),
                     name, session.season, titles[min(titles)])
            return True
        log.info("IMDb has no episode titles for %s season %d%s: TMDB's instead", session.show, session.season,
                 "" if imdb.has_episodes(cfg.cache_dir) else " (its data files are still coming in)")
    if session.episode_titles and source == "tmdb":  # TMDB's titles are already there
        return True
    session.episode_titles = {}
    found = tmdb_fill_titles(session, cfg.tmdb.api_key, fetch)
    if found:
        session.titles_source = "tmdb"
    return found


def apply_known_titles(plans: list[EpisodePlan], session: Session | None) -> None:
    """Fill in episode titles from the session's cache (IMDb or TMDB). Call again after
    renumbering: those titles follow the numbers. Titles typed by the user always stay; TheDiscDB's
    stay too, unless the cache holds IMDb's (you asked for IMDb's titles)."""
    if not session or not session.episode_titles:
        return
    source = "imdb" if session.titles_source.startswith("imdb") else "tmdb"
    keep = ("user",) if source == "imdb" else ("thediscdb", "user")
    for p in plans:
        if p.kind != "episode" or p.title_from in keep:
            continue
        if p.season and session.season and p.season != session.season:       # the next season, on this disc too
            nxt = getattr(session, "following", None)
            if nxt is None or nxt.season != p.season:
                continue
            p.episode_title, p.title_from = nxt.episode_titles.get(str(p.episode), ""), source
            continue
        numbers = p.numbers or ([p.episode] if p.episode is not None else [])
        names = [session.episode_titles.get(str(n), "") for n in numbers]
        name = " / ".join(names) if all(names) else (names[0] if names else "")     # a double episode: both
        if not name and p.title_from in ("thediscdb", "known"):
            continue                                 # IMDb lacks this one: TheDiscDB's title stays
        p.episode_title, p.title_from = name, source if name else ""
