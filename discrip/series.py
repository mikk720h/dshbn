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
from discrip.titlepick import duplicates, find_play_all, match_db_titles

SIMILAR_LENGTH_RATIO = 1.6   # longest/shortest episode candidate for the "looks like a series" guess
MIN_EXTRA_SECONDS = 60


# --------------------------------------------------------------------------- mode detection

@dataclass
class ModeGuess:
    mode: str              # movie | series
    confirm: bool          # True = a guess the user should confirm
    reason: str


def episode_candidates(info: DiscInfo, sc: SeriesConfig) -> list[Title]:
    play_all = find_play_all(info.titles)
    in_range = [t for t in info.titles if sc.min_episode_seconds <= t.duration <= sc.max_episode_seconds]
    dups = duplicates(in_range)
    return [t for t in in_range if t.id not in play_all and t.id not in dups]


def detect_mode(info: DiscInfo, db: DbDisc | None, sc: SeriesConfig, requested: str = "auto",
                session_active: bool = False) -> ModeGuess:
    if requested in ("movie", "series"):
        return ModeGuess(requested, False, f"--mode {requested}")
    if db and db.media_type:
        mode = "series" if db.media_type.lower() == "series" else "movie"
        return ModeGuess(mode, False, f"TheDiscDB: {db.media_type}")
    eps = episode_candidates(info, sc)
    if len(eps) >= 3:
        lengths = [t.duration for t in eps]
        if max(lengths) <= min(lengths) * SIMILAR_LENGTH_RATIO:
            return ModeGuess("series", not session_active,
                             f"{len(eps)} titles of similar length ({min(lengths) // 60}-{max(lengths) // 60} min)")
    if session_active:
        return ModeGuess("series", True, "a series session is active")
    return ModeGuess("movie", False, "no episode-like titles")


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
    pending_review: list = field(default_factory=list)   # discs ripped in watch mode, naming not final
    track_choices: dict = field(default_factory=dict)    # track layout -> {"audio": [...], "subtitles": [...]}

    @property
    def file_name(self) -> str:
        return f"{safe_name(self.show)}-S{self.season:02d}.json"

    def has_disc(self, key: str) -> bool:
        return key in self.discs

    def record_disc(self, key: str, label: str, episodes: list[int]) -> None:
        self.discs[key] = {"label": label, "episodes": sorted(episodes), "when": time.strftime("%Y-%m-%d %H:%M")}
        if episodes:
            self.next_episode = max(self.next_episode, max(episodes) + 1)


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
            return None

    def save(self, session: Session) -> None:
        self._write(self.dir / session.file_name, asdict(session))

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

    def rename(self, session: Session, show: str, season: int) -> Session:
        """Give a session a new show name and/or season (moves its file, keeps it active)."""
        was_active = (a := self.active()) is not None and a.file_name == session.file_name
        old_file = self.dir / session.file_name
        new_file = self.dir / Session(show, season).file_name
        if new_file != old_file and new_file.exists():
            raise ValueError(f"A session for {show} season {season} already exists; end this one and start "
                             f"that one instead")
        session.show, session.season = show, season
        self.save(session)
        if old_file != new_file:
            old_file.unlink(missing_ok=True)
        if was_active:
            self._write(self.dir / "active.json", {"file": session.file_name})
        return session

    def all(self) -> list[Session]:
        return [s for p in sorted(self.dir.glob("*-S*.json")) if (s := self.load(p.name))]


# --------------------------------------------------------------------------- episode planning

@dataclass
class EpisodePlan:
    title: Title
    include: bool
    season: int
    episode: int | None = None
    episode_title: str = ""
    kind: str = "episode"     # episode | extra
    note: str = ""            # why skipped / where the numbers came from
    title_from: str = ""      # thediscdb | tmdb | user ("" = none yet)

    @property
    def code(self) -> str:
        if self.kind == "extra":
            return "extra"
        return f"S{self.season:02d}E{self.episode:02d}" if self.episode is not None else f"S{self.season:02d}E??"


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
    return plans, source


def _expand_parts(plans: list[EpisodePlan], parts: dict, sc: SeriesConfig, season: int, first_episode: int,
                  source: str) -> list[EpisodePlan]:
    out = []
    for p in plans:
        pieces = parts.get(p.title.id)
        if not pieces:
            out.append(p)
            continue
        src = p.title.source_file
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
            if kind == "episode":
                # a title holding several episodes ("8-14"): names joined with " / " so that
                # _expand_parts can hand one to each piece
                names = dt.episode_names() if dt.episode_count > 1 else []
                title = " / ".join(names) if names else dt.item_title
                plans.append(EpisodePlan(t, True, dt.season or season, dt.episode, title, "episode",
                                         "TheDiscDB", "thediscdb" if title else ""))
            elif kind in ("extra", "other", "deletedscene", "trailer"):
                plans.append(EpisodePlan(t, sc.rip_extras, dt.season or season, None, dt.item_title, "extra",
                                         "TheDiscDB extra", "thediscdb"))
        if any(p.kind == "episode" for p in plans):
            plans.sort(key=lambda p: (p.kind != "episode", p.season, p.episode or 0, _playlist_order(p.title)))
            return plans, "thediscdb"
        log.warning("TheDiscDB knows this disc but no episode playlists match; using heuristics")

    play_all = find_play_all(info.titles)
    in_range = [t for t in info.titles if sc.min_episode_seconds <= t.duration <= sc.max_episode_seconds]
    dups = duplicates(in_range)
    plans = []
    number = first_episode
    for t in sorted(info.titles, key=_playlist_order):
        if t.id in play_all:
            plans.append(EpisodePlan(t, False, season, kind="extra", note="skipped: play all"))
        elif t.id in dups:
            plans.append(EpisodePlan(t, False, season, kind="extra", note=f"skipped: duplicate of {dups[t.id]}"))
        elif t.duration > sc.max_episode_seconds:
            plans.append(EpisodePlan(t, False, season, kind="extra", note="skipped: too long (play all?)"))
        elif t.duration >= sc.min_episode_seconds:
            plans.append(EpisodePlan(t, True, season, number, note="guess: disc order"))
            number += 1
        elif t.duration >= MIN_EXTRA_SECONDS:
            plans.append(EpisodePlan(t, sc.rip_extras, season, kind="extra", note="extra (short)"))
    return plans, "heuristic"


# --------------------------------------------------------------------------- review edits (CLI + GUI)

def included_episodes(plans: list[EpisodePlan]) -> list[EpisodePlan]:
    return [p for p in plans if p.include and p.kind == "episode"]


def renumber(plans: list[EpisodePlan], first_episode: int) -> None:
    """Number the ticked episodes in list order, starting at first_episode."""
    n = first_episode
    for p in plans:
        if p.kind == "episode":
            if p.include:
                p.episode = n
                n += 1
            else:
                p.episode = None


def first_number(plans: list[EpisodePlan], default: int) -> int:
    nums = [p.episode for p in included_episodes(plans) if p.episode is not None]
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


def set_episode(plans: list[EpisodePlan], title_id: int, episode: int) -> None:
    for p in plans:
        if p.title.id == title_id:
            p.episode, p.kind, p.include = episode, "episode", True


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
        key = (p.season, p.episode)
        if key in seen:
            problems.append(f"titles {seen[key]} and {p.title.id} are both {p.code}")
        seen[key] = p.title.id
    return problems


# --------------------------------------------------------------------------- naming

def episode_name(template: str, show: str, season: int, episode: int, episode_title: str = "") -> str:
    s = template.format(show=show, season=season, episode=episode, episode_title=episode_title or "")
    s = re.sub(r"(\s*-\s*)+$", "", s.strip())          # "Show - S01E01 - " -> "Show - S01E01"
    return re.sub(r"\s+-\s+-\s+", " - ", s)


def episode_path(cfg: Config, show: str, plan: EpisodePlan, ext: str) -> Path:
    season_dir = Path(cfg.paths.series_dir) / safe_name(show) / f"Season {plan.season:02d}"
    if plan.kind == "extra":
        name = plan.episode_title or f"{plan.title.source_file or 'title'} {plan.title.id}"
        return season_dir / "Extras" / f"{safe_name(name)}.{ext}"
    title = plan.episode_title
    return season_dir / f"{safe_name(episode_name(cfg.series.naming, show, plan.season, plan.episode, title))}.{ext}"


# --------------------------------------------------------------------------- TMDB (optional)

TMDB_API = "https://api.themoviedb.org/3"


def is_tmdb_token(key: str) -> bool:
    """TMDB's "API Read Access Token" (a long eyJ... token) rather than the 32-character "API Key"."""
    return key.count(".") == 2 and len(key) > 60


def tmdb_fill_titles(session: Session, api_key: str, fetch: Callable | None = None) -> bool:
    """Look the show up once per session and cache this season's episode titles in it."""
    if not api_key or session.episode_titles:
        return bool(session.episode_titles)
    fetch = fetch or _urllib_fetch
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    api_key = api_key.strip()
    if is_tmdb_token(api_key):          # the long "API Read Access Token": sent as a header
        headers["Authorization"] = f"Bearer {api_key}"
        key_param = {}
    else:                               # the short "API Key": sent in the address
        key_param = {"api_key": api_key}
    try:
        if session.tmdb_id is None:
            q = urllib.parse.urlencode({**key_param, "query": session.show,
                                        **({"first_air_date_year": session.year} if session.year else {})})
            results = json.loads(fetch(f"{TMDB_API}/search/tv?{q}", None, headers, 10)).get("results") or []
            if not results:
                log.info("TMDB: no show called %r", session.show)
                return False
            session.tmdb_id = int(results[0]["id"])
        q = urllib.parse.urlencode(key_param)
        url = f"{TMDB_API}/tv/{session.tmdb_id}/season/{session.season}" + (f"?{q}" if q else "")
        season = json.loads(fetch(url, None, headers, 10))
    except Exception as exc:  # noqa: BLE001 - optional feature, never fatal
        log.warning("TMDB lookup failed: %s", exc)
        return False
    session.episode_titles = {str(e["episode_number"]): e.get("name", "") for e in season.get("episodes", [])
                              if "episode_number" in e}
    log.info("TMDB: %d episode titles for %s season %d", len(session.episode_titles), session.show, session.season)
    return True


def apply_known_titles(plans: list[EpisodePlan], session: Session | None) -> None:
    """Fill in episode titles from the session's TMDB cache. Call again after renumbering:
    TMDB titles follow the numbers; titles from TheDiscDB or typed by the user stay."""
    if not session or not session.episode_titles:
        return
    for p in plans:
        if p.kind != "episode" or p.title_from in ("thediscdb", "user"):
            continue
        name = session.episode_titles.get(str(p.episode), "") if p.episode is not None else ""
        p.episode_title, p.title_from = name, "tmdb" if name else ""
