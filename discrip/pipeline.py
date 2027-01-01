"""One disc, start to finish: scan -> decide -> rip -> verify -> queue encodes.

UI-independent. Everything that needs a human goes through a `UI` object: the CLI passes a
terminal implementation, `watch` passes NonInteractiveUI, the GUI passes dialogs.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
import time
from collections import ChainMap
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from discrip import discinfo, drivespeed, dvdifo, handbrake, identify, makemkv, playlist, proc, rawdir, seasonhelp, series, subcheck, \
    tracknames, tracks
from discrip.addtitles import AddTitles
from discrip.config import Config, describe_extra
from discrip.jobqueue import DONE, FAILED, HELD, PENDING, EncodeQueue, Job, move_output, move_output_later
from discrip.logsetup import log
from discrip.progress import fmt_duration
from discrip.robot import DRIVE_EMPTY_OPEN
from discrip.naming import (clean_label, edition_label, format_name, id_tag, label_initials, long_path, movie_name,
                            plan_movie_outputs, safe_name)
from discrip.thediscdb import TheDiscDB
from discrip.titlepick import (FEATURE_MIN, Film, KnownDiscs, Pick, TitlePickError, extra_reason, find_by_source,
                               is_other_film, long_extras, match_db_titles, other_films, remember)
from discrip.tools import Toolset
from discrip.verify import VerifyError, norm_lang, verify_probe


class Cancelled(Exception):
    """The user pressed Cancel; the rip stops before its next step (files ripped so far are kept)."""


class UI:
    """Questions the pipeline may ask. Returning None means 'nobody to ask' (watch mode)."""

    def cancelled(self) -> bool:
        return False

    def ask_titles(self, candidates, why: str) -> list[int] | None:
        return None

    def confirm(self, question: str, default: bool = True) -> bool | None:
        return None

    def ask_text(self, question: str, default: str = "") -> str | None:
        return None

    def ask_film(self, label: str, duration: int | None, why: str, guesses) -> dict | None:
        """Which film is this disc? `guesses()` looks up at most three (as film_candidates gives them, plus
        "minutes"). The one picked, one typed ({"name", "year"}), or None: nobody to ask, or keep the name."""
        return None

    def ask_editions(self, display: str, titles: list, suggested: dict[int, str]) -> dict[int, tuple[str, int]] | None:
        """Several versions of one film: {title id: (version name, place in the list, 1 = first)}.
        `suggested` is each title's name to begin with. None = nobody to ask."""
        return None

    def ask_languages(self, question: str, offered: list, suggested: list[str]) -> list[str] | None:
        """Which of `offered` [(code, has audio, has subtitles)] to keep on this disc too: entries like
        "jpn" (audio and subtitles), "jpn/a" (audio), "jpn/s" (subtitles); [] = none, None = nobody to
        ask. `suggested` is ticked to begin with."""
        return None

    def review_episodes(self, plans, show: str, naming: str, first_episode: int, session) -> bool | None:
        return None

    def ask_other_disc(self, what: str, show: str, unnamed: bool) -> str | None:
        """Start a series: the disc that went in is `what` ("the film Alien"), not a disc of `show` ("" = no
        series begun yet). "new" = start it, "back" = back to the series, "same" = it is a disc of `show`
        after all, only when the disc is `unnamed` (its own text says nothing); None = nobody to ask (back)."""
        return None

    def ask_tracks(self, title, groups) -> dict[int, list[int]] | None:
        """groups: tracks.TrackGroup list. Return {group index: track numbers to keep}."""
        return None

    def ask_subtitle_language(self, lang: str, path: Path, candidates) -> int | None:
        """Your `lang` subtitle track on a DVD is empty: which of `candidates` (playlist.SubTrack,
        in `path`) holds the `lang` subtitles? The track id, playlist.NONE_OF_THEM, or None when
        nobody can answer (then every candidate is kept as it is tagged)."""
        return None

    def rip_progress(self, fraction: float, status: str) -> None:
        pass

    def rip_step(self, status: str) -> None:
        """A step after the rip that has no progress of its own (checking the rip, reading its
        subtitles or chapters before it is cut): say what is going on, so the bar isn't stuck at 100%."""
        pass

    def rip_eta(self, seconds: float | None) -> None:
        """Time left for the title being ripped, the drive's pauses left out of its speed. Comes
        right before the rip_progress call it belongs to."""

    def rip_started(self, label: str, index: int, total: int) -> None:
        pass

    def rip_sizes(self, now: int, after: int) -> None:
        """Bytes of what is ripped next and of everything after it on this disc (0, 0 = not known).
        Comes right before the rip_started call it belongs to."""

    def disc_identified(self, name: str, year: int | None, kind: str, note: str = "") -> None:
        """What the disc is ("movie" / "tv"), e.g. to show its title and poster."""

    def disc_details(self, details: dict) -> None:
        """More about the disc for the window: "format" ("DVD · PAL 576"), "found" (how it was named),
        "language" (the show's original language), "skipped" (what you skipped on the show's earlier discs),
        "season" (discinfo.season_list: the show's episode list), "episode_plans" (this disc's plans)."""


NonInteractiveUI = UI


@dataclass
class RipOptions:
    source: str = ""
    name: str = ""
    year: int | None = None
    titles: list[int] | None = None
    mode: str = "auto"              # auto | movie | series
    encode: bool = True
    extra_languages: list[str] = field(default_factory=list)   # this disc only, on top of [languages]
    subtitle_pick: list[int] = field(default_factory=list)     # picked in the disc check (this rip only)
    episodes: int = 0               # "this disc has N episodes": cut the play-all title into N (0 = find out)
    show_choice: "ShowChoice | None" = None   # Wrong show picked in the window while this disc rips
    skip_title: "SkipTitle | None" = None     # Skip this title, pressed in the window on a bad disc
    add_titles: "AddTitles | None" = None     # titles you add in the window while the disc rips
    read_tested: bool = False       # this disc passed the read test (the rip starts over with another language)
    film_only: bool = False         # Film only: no bonus film, short or extra from this disc
    language_answer: list[str] | None = None  # your answer to "other languages?" (kept with a show's session)
    resume: dict | None = None      # filled by a rip that runs: what it needs to go on when the disc came out
    series_only: bool = False       # started by itself (Start a series): a film or another show is asked about first
    in_turn: bool = False           # Start a series: the disc is taken for the next one, never guessed to be a later
    follows: tuple | None = None    # ... and the (show, season) finished just before it: the next season comes next
    shorts: list | None = None      # the short films this disc is full of (shorts.series_of_shorts)
    have_asked: bool = False        # "you already have this film" was asked (the rip starts over: not again)
    same_series: bool = False       # you said it is a disc of the current series: not asked again


@dataclass
class RipResult:
    label: str = ""
    mode: str = "movie"
    ripped: list[Path] = field(default_factory=list)
    jobs: list[Job] = field(default_factory=list)
    flagged: str = ""
    skipped: str = ""               # reason the disc was not ripped
    note: str = ""                  # e.g. "disc 2 of 6"
    season_done: str = ""           # "Heroes season 3": every episode is in, so the session was ended
    send_back: bool = False         # not a disc of the series: it comes out, for you to put the right one in
    last_disc: bool = False         # the box set's last disc (TheDiscDB): what's missing is shown
    warning: str = ""               # a small heads-up, not a red flag (the last disc ends short of the season)


def _raw_dir(cfg: Config, label: str) -> Path:
    """A new, empty folder per disc, cleaned up if the rip stops before it's done (rawdir)."""
    return rawdir.create(cfg.paths.rip_dir, label)


@contextlib.contextmanager
def _rip_slot(queue: EncodeQueue | None, cfg: Config):
    """While a disc rips (unless encode_while_ripping): no new encode starts, and one that is
    already running is frozen in place, so MakeMKV gets the whole PC and the disc comes out
    sooner. While you have paused the rip, encoding goes on meanwhile. Afterwards the frozen encode carries on where it was and the queue continues."""
    if queue is None:
        yield
        return
    with queue.ripping():
        wait = not cfg.behavior.encode_while_ripping
        paused = proc.rip_begins() if wait else 0
        if paused:
            log.info("Paused the running encode while the disc rips; it carries on afterwards.")
        try:
            yield
        finally:
            if wait:
                proc.rip_ends()
            if paused:
                log.info("The paused encode carries on.")


def missing_audio_languages(cfg: Config, sc) -> list[str]:
    """When the disc's main title (the longest, but no extra longer than the film) keeps no audio in [languages]: the languages it does
    have (to offer instead). [] when there is wanted audio, or no audio at all."""
    if not sc.info.titles:
        return []
    extras = long_extras(sc.info.titles, cfg.languages)
    main = max((t for t in sc.info.titles if t.id not in extras), key=lambda t: t.duration)
    audio = [s for s in main.streams if s.type == "audio"]
    kept = [d for d in makemkv.predict_tracks(main, cfg.languages) if d.keep and d.stream.type == "audio"]
    if kept or not audio:
        return []
    return sorted({s.lang for s in audio if s.lang and not s.untagged})


# the languages a country's films are mostly made in (ISO 3166 -> ISO 639-2)
COUNTRY_LANGUAGES = {
    "US": {"eng"}, "GB": {"eng"}, "CA": {"eng", "fre"}, "AU": {"eng"}, "NZ": {"eng"}, "IE": {"eng"},
    "JP": {"jpn"}, "CN": {"chi"}, "HK": {"chi"}, "TW": {"chi"}, "KR": {"kor"}, "FR": {"fre"}, "BE": {"fre", "dut"},
    "DE": {"ger"}, "AT": {"ger"}, "CH": {"ger", "fre", "ita"}, "IT": {"ita"}, "ES": {"spa"}, "MX": {"spa"},
    "AR": {"spa"}, "BR": {"por"}, "PT": {"por"}, "SE": {"swe"}, "NO": {"nor"}, "FI": {"fin"}, "DK": {"dan"},
    "IS": {"ice"}, "NL": {"dut"}, "PL": {"pol"}, "RU": {"rus"}, "IN": {"hin"}, "TH": {"tha"}, "TR": {"tur"},
    "HU": {"hun"}, "CZ": {"cze"}, "GR": {"gre"}, "IL": {"heb"},
}


def film_imdb_id(cfg, name: str, year: int | None, tmdb_id: int | None, fetch=None,
                 kind: str = "movie") -> str:
    """The film's IMDb number for its folder name ("tt0078748"): TMDB's, else IMDb's own data files
    (the exact name and the same year, most votes). "" when unsure: no year, no name, no match."""
    from discrip import imdb
    if cfg.behavior.folder_ids == "none" or not name:
        return ""
    found = series.tmdb_imdb_id(cfg.tmdb.api_key, kind, tmdb_id, fetch) if cfg.tmdb.api_key else ""
    if not found and cfg.imdb.enabled and year:
        hits = [t for t in imdb.search(cfg.cache_dir, name, kind) if t.year == year]
        found = max(hits, key=lambda t: t.votes).imdb_id if hits else ""
    return found


def _imdb_to_tmdb(api_key: str, cache_dir, name: str, kind: str, year: int | None, fetch) -> int | None:
    """TMDB's id of the film/show IMDb finds for a name (when TMDB's own name search finds nothing):
    IMDb's best match (exact name, the year if known, most votes), looked up on TMDB by its IMDb id."""
    import json
    import urllib.parse
    from discrip import imdb
    from discrip.series import TMDB_API, _tmdb_auth
    if cache_dir is None:
        return None
    found = [t for t in imdb.search(cache_dir, name, kind) if not year or not t.year or abs(t.year - year) <= 1]
    if not found:
        return None
    best = max(found, key=lambda t: t.votes)
    headers, kp = _tmdb_auth(api_key)
    q = urllib.parse.urlencode({**kp, "external_source": "imdb_id"})
    data = json.loads(fetch(f"{TMDB_API}/find/{best.imdb_id}?{q}", None, headers, 10))
    hits = data.get("tv_results" if kind == "tv" else "movie_results") or []
    if hits:
        log.info("TMDB doesn't know %r by name; IMDb does (%s, %s): its TMDB entry is used", name, best.title,
                 best.year or "year unknown")
    return int(hits[0]["id"]) if hits else None


def _ids(session) -> tuple:
    """What a show's folder is named with and found by: its year, TMDB id and IMDb id."""
    return session.year, session.tmdb_id, session.imdb_id


def show_imdb_id(cfg, name: str, year: int | None, tmdb_id: int | None, fetch=None) -> str:
    """film_imdb_id, for a show."""
    return film_imdb_id(cfg, name, year, tmdb_id, fetch, kind="tv")


def settle_show(cfg, session, fetch=None) -> bool:
    """The show's year and its TMDB and IMDb ids, which its new folder is named with
    ("Lost (2004) [imdbid-tt0411008] [tmdbid-4607]"); True when TMDB's is known. Never raises."""
    known = _settle_tmdb(cfg, session, fetch)
    if not session.imdb_id:
        session.imdb_id = show_imdb_id(cfg, session.show, session.year, session.tmdb_id, fetch)
    return known


def _settle_tmdb(cfg, session, fetch=None) -> bool:
    """The show's year and TMDB id: by name on TMDB; when TMDB spells the name differently, through IMDb. Says so in the log when it can't be told."""
    from discrip import imdb
    from discrip.thediscdb import _urllib_fetch
    if series.pin_show(session, cfg.tmdb.api_key, *([fetch] if fetch else [])):
        return True
    if cfg.imdb.enabled:
        hits = [t for t in imdb.search(cfg.cache_dir, session.show, "tv")
                if t.year and (not session.year or abs(t.year - session.year) <= 1)
                and (not session.made or t.year <= session.made)]
        best = max(hits, key=lambda t: t.votes, default=None)
        if best is not None:
            if cfg.tmdb.api_key:
                try:
                    session.tmdb_id = _imdb_to_tmdb(cfg.tmdb.api_key, cfg.cache_dir, session.show, "tv", best.year,
                                                    fetch or _urllib_fetch)
                except Exception as exc:  # noqa: BLE001 - optional
                    log.info("TMDB lookup failed: %s", exc)
            session.year = session.year or best.year
    if session.tmdb_id is None and cfg.behavior.folder_ids != "none":
        log.warning("%s wasn't found on TMDB: a new folder for it gets no TMDB id in its name%s", session.show,
                    "" if cfg.tmdb.api_key else " (Settings: the TMDB key is missing)")
    return session.tmdb_id is not None


def _tmdb_film_language(api_key: str, kinds, name: str, year: int | None, cache_dir=None) -> tuple[str, str]:
    """(original language, why it's believable) from TMDB, double-checked: the language has to
    fit the country the film or show is from (Akira: Japanese, Japan), or be one of the languages
    spoken in it. ('', '') when TMDB doesn't know it or the two don't agree. When TMDB's name search
    finds nothing, IMDb finds the film and TMDB is asked by its IMDb id (cache_dir: IMDb's data files)."""
    import json
    import urllib.parse
    from discrip.series import LANG_1_TO_2, TMDB_API, _tmdb_auth
    from discrip.thediscdb import _urllib_fetch
    headers, kp = _tmdb_auth(api_key)
    for kind in kinds:
        year_key = "first_air_date_year" if kind == "tv" else "year"
        try:
            q = urllib.parse.urlencode({**kp, "query": name, **({year_key: year} if year else {})})
            hits = json.loads(_urllib_fetch(f"{TMDB_API}/search/{kind}?{q}", None, headers, 10)).get("results") or []
            found_id = hits[0]["id"] if hits else _imdb_to_tmdb(api_key, cache_dir, name, kind, year, _urllib_fetch)
            if not found_id:
                continue
            p = urllib.parse.urlencode(kp)
            info = json.loads(_urllib_fetch(f"{TMDB_API}/{kind}/{found_id}" + (f"?{p}" if p else ""),
                                            None, headers, 10))
        except Exception as exc:  # noqa: BLE001 - optional, never fatal
            log.info("TMDB lookup of %r's language failed: %s", name, exc)
            return "", ""
        code = (info.get("original_language") or "").lower()
        lang = LANG_1_TO_2.get(code, code)
        countries = [c.get("iso_3166_1", "") for c in info.get("production_countries") or []] + \
            list(info.get("origin_country") or [])
        spoken = {LANG_1_TO_2.get(x.get("iso_639_1", ""), x.get("iso_639_1", "")) for x in info.get("spoken_languages") or []}
        title = info.get("title") or info.get("name") or name
        if not lang:
            return "", ""
        from_country = [c for c in dict.fromkeys(countries) if lang in COUNTRY_LANGUAGES.get(c, set())]
        if from_country:
            return lang, f"TMDB: {title}, made in {', '.join(from_country)}"
        if lang in spoken and not any(c in COUNTRY_LANGUAGES for c in countries):
            return lang, f"TMDB: {title}, spoken in it"
        log.info("TMDB says %s is originally in %s, but it's from %s: not trusted, nothing asked", title, lang,
                 ", ".join(countries) or "an unknown country")
        return "", ""
    return "", ""


def other_languages(cfg: Config, sc) -> list[tuple[str, bool, bool]]:
    """[(code, has audio, has subtitles)] for the languages the disc's main title has audio in that
    you don't keep (the ones worth offering). Subtitle-only languages aren't offered: a Blu-ray has
    a dozen of them."""
    if not sc.info.titles:
        return []
    main = max(sc.info.titles, key=lambda t: t.duration)
    tagged = [(s.type, norm_lang(s.lang)) for s in main.streams if s.lang and not s.untagged]
    wanted = {norm_lang(c) for c in cfg.languages.audio}
    audio = list(dict.fromkeys(code for kind, code in tagged if kind == "audio" and code not in wanted))
    subs = {code for kind, code in tagged if kind == "subtitle"}
    return [(code, True, code in subs) for code in audio]


def original_language(cfg: Config, sc) -> tuple[str, str]:
    """(language, why) when the disc's film or show was made in a language that isn't one of your
    audio languages, and the disc has audio in it: Akira -> ('jpn', 'TMDB: Akira, made in JP').
    ('', 'yours') / ('', 'not on the disc') when TMDB is sure and there's nothing to ask, ('', 'no TMDB
    key') without TMDB; ('', '') when TMDB can't tell (then the disc's other languages are offered).
    From TMDB (found through IMDb when TMDB doesn't know the name), double-checked against the
    country it's from; never the disc's first audio track (discs often list a dub first), and never
    IMDb alone (its data files don't say where a film is from). ('', '') when it's one of yours, isn't on the disc, or
    isn't sure."""
    if not sc.info.titles:
        return "", ""
    if not cfg.tmdb.api_key:
        return "", "no TMDB key"                # nothing to tell the language by: no box at all
    main = max(sc.info.titles, key=lambda t: t.duration)
    on_disc = {norm_lang(s.lang) for s in main.streams if s.type == "audio" and s.lang and not s.untagged}
    wanted = {norm_lang(c) for c in cfg.languages.audio}
    name = sc.db.media_title if sc.db and sc.db.media_title else clean_label(sc.label)
    if not name or not on_disc - wanted:            # nothing on the disc that you don't keep already
        return "", ""
    kinds = ("tv", "movie") if sc.db and (sc.db.media_type or "").lower() == "series" else ("movie", "tv")
    lang, why = _tmdb_film_language(cfg.tmdb.api_key, kinds, name, sc.db.year if sc.db else None,
                                    cfg.cache_dir if cfg.imdb.enabled else None)
    if not lang:
        return "", ""
    if lang in wanted:
        return "", "yours"
    if lang not in on_disc:
        return "", "not on the disc"
    return lang, why


def show_session_for(cfg: Config, sc):
    """The saved series session of the show this disc is from (the current one first), by TheDiscDB's
    name or the disc's label ('FIREFLYUS_D2' -> Firefly). None for a film or a show not ripped before."""
    store = series.SessionStore(cfg.state_dir)
    names = ([sc.db.media_title] if sc.db and sc.db.media_title else []) + series.show_variants(sc.label)
    active = store.active()
    for s in ([active] if active else []) + sorted(store.all(), key=lambda x: max(
            [d.get("when", "") for d in x.discs.values()] or [""]), reverse=True):
        if any(n and series.same_show(n, s.show) for n in names):
            return s
    return None


def disc_format(sc) -> str:
    """'DVD · PAL 576', 'Blu-ray · 1080p': the disc type and the main title's picture."""
    kind = identify.kind_from_info(sc.info)
    text = {"dvd": "DVD", "bluray": "Blu-ray"}.get(kind or "", "Disc")
    if not sc.info.titles:
        return text
    main = max(sc.info.titles, key=lambda t: t.duration)
    video = next((s for s in main.streams if s.type == "video"), None)
    if video is None:
        return text
    height = str(video.attrs.get(19, "")).split("x")[-1].strip()
    rate = str(video.attrs.get(21, ""))
    if not height.isdigit():
        return text
    if kind == "dvd":
        tv = "PAL" if rate.startswith("25") else "NTSC" if rate.startswith(("29", "30", "59")) else ""
        return f"{text} · {tv} {height}".replace("  ", " ")
    return f"{text} · {height}p"


def _ask_other_language(cfg: Config, ui, sc, answered: list | None = None) -> list[str] | None:
    """When you click Rip: a film made in a language you don't keep (Akira: Japanese) asks "Are you
    sure you don't want Japanese too?", with its audio and subtitles ticked. When TMDB can't tell
    which language it was made in, the disc's other audio languages are offered, nothing ticked.
    Returns what to keep too ("jpn", "jpn/a", "jpn/s"); [] = nothing (you said so); None = nothing,
    and nobody was asked. `answered`: what you said on another disc of the same show, used without
    asking again."""
    offered = other_languages(cfg, sc)
    if not offered:
        return None
    if answered is not None:
        keep = [a for a in answered if a.split("/")[0] in {c for c, _, _ in offered}]
        log.info("'%s': other languages as on the show's other discs: %s", sc.label,
                 describe_extra(keep) if keep else "none (you said no)")
        return keep
    title = sc.db.media_title if sc.db and sc.db.media_title else clean_label(sc.label) or sc.label
    mine = " and ".join(tracks.lang_name(c) for c in cfg.languages.audio)
    lang, where = original_language(cfg, sc)
    if where and not lang:                  # TMDB is sure it's one of yours (or not on the disc), or no TMDB
        return None
    if lang:
        name = tracks.lang_name(lang)
        subs = next((s for c, _, s in offered if c == lang), False)
        question = (f"'{title}' is originally in {name} ({where}), and the disc has {name} audio. You are "
                    f"only keeping {mine}.\n\nAre you sure you don't want {name} too? Tick its audio, its "
                    f"subtitles or both, for this disc only (nothing ticked = rip with {mine} only).")
        suggested = [lang if subs else f"{lang}/a"]
    else:
        names = ", ".join(tracks.lang_name(c) for c, _, _ in offered)
        question = (f"DiscRip couldn't tell which language '{title}' was made in. Besides {mine}, the disc has "
                    f"{names} audio.\n\nKeep any of them for this disc? Tick audio, subtitles or both "
                    f"(nothing ticked = rip with {mine} only).")
        suggested = []
    picked = ui.ask_languages(question, offered, suggested)
    if picked is None:
        if lang:
            log.info("'%s' is originally in %s; nobody to ask, so it's ripped with %s only (Extra language... "
                     "keeps it next time)", title, tracks.lang_name(lang), mine)
        return None
    return list(picked)


class SkipTitle:
    """**Skip this title**, pressed in the window while a bad disc rips: the window stops MakeMKV, the
    title being ripped is left out (no second try), and the rip goes on with the next title."""

    def __init__(self):
        import threading
        self._pressed = threading.Event()

    def press(self) -> None:
        self._pressed.set()

    def pressed(self) -> bool:
        return self._pressed.is_set()

    def take(self) -> bool:
        was = self._pressed.is_set()
        self._pressed.clear()
        return was


def _skip_pressed(sc) -> bool:
    skip = sc.stats.get("skip")
    return skip is not None and skip.pressed()


def _took_skip(sc, what: str) -> bool:
    """The rip of `what` stopped because you pressed Skip this title: noted, and the rip goes on."""
    skip = sc.stats.get("skip")
    if skip is None or not skip.take():
        return False
    log.warning("Skipped %s (you pressed Skip this title); the rip goes on with the next title", what)
    sc.stats.setdefault("skipped", []).append(what)
    return True


def _flag_read_errors(sc, result) -> None:
    skipped = sc.stats.get("skipped") or []
    if skipped:
        note = (f"skipped for now: {', '.join(skipped)} (put the disc in again later: only "
                f"{'that title is' if len(skipped) == 1 else 'those titles are'} ripped)")
        result.flagged = f"{result.flagged}; {note}" if result.flagged else note
    n = sc.stats.get("read_errors", 0)
    if n >= makemkv.MANY_READ_ERRORS:
        note = f"{n} read errors: clean the disc and check the files"
        log.warning("'%s': %s", sc.label, note)
        result.flagged = f"{result.flagged}; {note}" if result.flagged else note
    elif n:
        log.info("'%s': %d read error(s) while ripping (MakeMKV recovered)", sc.label, n)


def differs(original: str, title: str) -> bool:
    """An original title worth showing next to the English one: different, and written in Latin
    letters (VLC shows the file's title when it starts playing, and Japanese, Chinese or Korean
    letters there are no help: '新世紀エヴァンゲリオン' is left out)."""
    norm = lambda s: re.sub(r"[^0-9a-z]+", "", (s or "").lower())   # noqa: E731
    return bool(original) and series.latin(original) and norm(original) != norm(title)


def _episode_title_tag(session, plan) -> str:
    """The file's own title: "Neon Genesis Evangelion (新世紀エヴァンゲリオン) S01E08 Asuka Strikes!"."""
    if not differs(session.original_title, session.show):
        return ""
    return f"{session.show} ({session.original_title}) {plan.code}" + (f" {plan.episode_title}" if plan.episode_title else "")


RETRY_READS = 64                    # MakeMKV's read retry count for the second try on a scratched disc


@contextlib.contextmanager
def _read_retries(cfg: Config, count: int | None):
    """MakeMKV's read retry count set to `count` while ripping, then put back. None = leave it."""
    if not count:
        yield
        return
    from discrip import mkvsettings
    backend = mkvsettings.settings_backend(cfg.makemkv.settings_file)
    saved = backend.read([mkvsettings.KEY_READ_RETRIES])
    if str(saved.get(mkvsettings.KEY_READ_RETRIES) or "") == str(count):
        yield
        return
    log.debug("MakeMKV read retries: %s for this rip (was %s)", count, saved.get(mkvsettings.KEY_READ_RETRIES))
    backend.write({mkvsettings.KEY_READ_RETRIES: str(count)})
    try:
        yield
    finally:
        backend.write(saved)


def _own_retries(cfg: Config) -> int:
    """The read retry count MakeMKV is set to (0 when unknown)."""
    from discrip import mkvsettings
    try:
        value = mkvsettings.settings_backend(cfg.makemkv.settings_file).read([mkvsettings.KEY_READ_RETRIES])
        return int(value.get(mkvsettings.KEY_READ_RETRIES) or 0)
    except (OSError, ValueError):
        return 0


WHOLE_COPY = ".whole-episode copy"  # the disc's copy to rip a cut-short episode from, in the rip folder
COPY_ROOM = 10 * 1024 ** 3          # room a DVD's copy needs (a dual-layer disc is ~8 GB)


def _rip_whole(cfg: Config, tools: Toolset, sc, title, raw_dir: Path, extra: list[str], ui: UI) -> Path | None:
    """MakeMKV reads only the first part of this episode (dvdifo): copy the disc, join the
    episode's parts into one in the copy's index, and rip the whole episode from the copy, the
    way you would by hand. None when that can't be done: then the part MakeMKV reads is ripped."""
    import shutil
    from discrip.robot import AP_DISK_SIZE_BYTES, AP_DURATION
    vts, pgc = dvdifo.title_sources(sc.info).get(title.id, (0, 0))
    if not vts:
        return None
    copy = Path(raw_dir) / WHOLE_COPY
    try:
        Path(raw_dir).mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(raw_dir).free < COPY_ROOM + title.size_bytes:
            log.warning("Title %d: no room to copy the disc for the whole episode (it needs ~10 GB): "
                        "ripping the part MakeMKV reads", title.id)
            return None
        log.info("Title %d: MakeMKV reads only %s of this %s episode: copying the disc to rip all of it",
                 title.id, fmt_duration(title.duration), fmt_duration(dvdifo.full_length(title)))
        made = makemkv.backup_disc(tools.makemkvcon, sc.source, copy,
                                   on_progress=lambda f, s: ui.rip_progress(f, "Copying the disc for the "
                                                                               "whole episode"))
        check_cancel(ui)
        if made is not None and made.is_dir():           # a VIDEO_TS folder
            mended, source = dvdifo.mend_copy(made, vts, pgc), f"file:{made.parent}"
        elif made is not None:                           # a disc image: its index found and mended in it
            mount = getattr(sc, "mount", None)
            try:
                ifo = (Path(mount) / "VIDEO_TS" / f"VTS_{vts:02d}_0.IFO").read_bytes() if mount else b""
            except OSError:
                ifo = b""
            mended, source = dvdifo.mend_image(made, ifo, pgc), f"iso:{made}"
        else:
            mended, source = False, ""
        if not mended:
            log.warning("Title %d: the disc's copy couldn't be mended: ripping the part MakeMKV reads", title.id)
            return None
        info = makemkv.disc_info(tools.makemkvcon, source, 0, extra)
        tid = next((t for t, src in dvdifo.title_sources(info).items() if src == (vts, pgc)), None)
        whole = info.title(tid) if tid is not None else None
        if whole is None or abs(whole.duration - dvdifo.full_length(title)) > 10:
            log.warning("Title %d: the mended copy doesn't hold the whole episode either: ripping the part "
                        "MakeMKV reads", title.id)
            return None
        raw = makemkv.rip_title(tools.makemkvcon, source, whole, raw_dir, 0, extra,
                                on_progress=ui.rip_progress, stats=sc.stats, on_eta=getattr(ui, "rip_eta", None))
        title.attrs[AP_DURATION] = whole.attrs.get(AP_DURATION, title.attrs.get(AP_DURATION))
        title.attrs[AP_DISK_SIZE_BYTES] = whole.attrs.get(AP_DISK_SIZE_BYTES, title.attrs.get(AP_DISK_SIZE_BYTES))
        title.attrs.pop(dvdifo.FULL_LENGTH, None)          # whole now: no flag, the right expected length
        log.info("Title %d: ripped whole (%s) from the mended copy of the disc", title.id,
                 fmt_duration(whole.duration))
        return raw
    except (OSError, makemkv.MakeMKVError) as e:
        log.warning("Title %d: ripping the whole episode from a copy of the disc failed (%s): ripping the part "
                    "MakeMKV reads", title.id, e)
        return None
    finally:
        shutil.rmtree(copy, ignore_errors=True)


def _rip_once(cfg: Config, tools: Toolset, sc, title, raw_dir: Path, extra: list[str], ui: UI) -> Path:
    """One makemkvcon rip of a title, with the time left (drive pauses left out of the speed)."""
    if dvdifo.cut_short(title) and str(sc.source).startswith("disc:"):
        raw = _rip_whole(cfg, tools, sc, title, raw_dir, extra, ui)
        if raw is not None:
            return raw
    return makemkv.rip_title(tools.makemkvcon, sc.source, title, raw_dir, 0, extra, on_progress=ui.rip_progress,
                             stats=sc.stats, on_eta=getattr(ui, "rip_eta", None))


SPACE_MARGIN = 1024 ** 3            # 1 GB kept free beyond the title itself


class NoSpaceError(OSError):
    """Not enough free space for the title about to be ripped (Watch flags the disc and goes on)."""


def check_space(raw_dir: Path, title, free=None) -> None:
    """Before a title rips: is there room for it in the rip folder? Raises NoSpaceError (nothing
    written) instead of failing halfway. `free`: bytes free (looked up when None)."""
    import shutil
    need = int(getattr(title, "size_bytes", 0) or 0)
    if not need:
        return                                         # MakeMKV didn't say: nothing to check
    if free is None:
        folder = Path(raw_dir)
        while not folder.exists() and folder.parent != folder:
            folder = folder.parent                     # the rip folder may not be made yet
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            return
    if free < need + SPACE_MARGIN:
        gb = 1024 ** 3
        raise NoSpaceError(f"not enough space to rip title {title.id}: it needs {need / gb:.1f} GB and "
                           f"{Path(raw_dir).anchor or raw_dir} has {free / gb:.1f} GB free (make room, or pick "
                           f"another rip folder in Settings)")


def _rip_with_retry(cfg: Config, tools: Toolset, sc, title, raw_dir: Path, extra: list[str], ui: UI) -> Path:
    """Rip a title, MakeMKV re-reading a bad spot only a few times ([makemkv] read_retries), so a
    scratch doesn't stall the rip for minutes. When that fails *with read errors*, try once more
    with MakeMKV re-reading every bad spot many more times (slower, but often gets through)."""
    check_space(raw_dir, title)
    before = sc.stats.get("read_errors", 0)
    files_before = {p.name for p in Path(raw_dir).glob("*.mkv")} if Path(raw_dir).is_dir() else set()
    try:
        with _read_retries(cfg, cfg.makemkv.read_retries), drivespeed.slower(sc, bool(sc.stats.get("slow"))):
            return _rip_once(cfg, tools, sc, title, raw_dir, extra, ui)
    except makemkv.MakeMKVError:
        if sc.stats.get("read_errors", 0) == before or ui.cancelled() or _skip_pressed(sc):
            raise                                      # (skipped by you: no second, slower try)
    retries = max(RETRY_READS, _own_retries(cfg))      # your own MakeMKV setting when it is higher
    log.warning("Title %d failed with read errors: trying once more, letting MakeMKV re-read each bad spot up "
                "to %d times (slower)", title.id, retries)
    for p in Path(raw_dir).glob("*.mkv"):
        if p.name not in files_before:
            p.unlink(missing_ok=True)                  # the failed attempt's half file
    sc.stats["slow"] = True                            # and the rest of this disc
    with _read_retries(cfg, retries), drivespeed.slower(sc):
        return _rip_once(cfg, tools, sc, title, raw_dir, extra, ui)


def check_cancel(ui: UI) -> None:
    if ui.cancelled():
        raise Cancelled("Cancelled")


def rip_tolerance(kind: str | None, duration: int | None) -> float:
    """How far (seconds) a rip's length may be from the scanned title length. MakeMKV's DVD lengths
    are rough (cells dropped at the end, NTSC timing): a 2:51 play-all came out 42 s longer."""
    if kind == "dvd":
        return max(10.0, (duration or 0) * 0.01)
    return max(5.0, (duration or 0) * 0.005)


def _rip_sizes(sc, titles: list) -> tuple[int, int]:
    """(bytes of titles[0], bytes of the rest) still to be read from the disc. Pieces of one long title are
    one read; what the one-run rip already fetched is none; (0, 0) when a size isn't known."""
    whole = {t.id: t for t in sc.info.titles}
    ready = sc.stats.get("at_once") or {}
    seen, sizes = set(), []
    for t in titles:
        tid = t.parent_id if isinstance(t, playlist.TitlePart) else t.id
        if tid in seen or tid in ready:
            sizes.append(0)
            continue
        seen.add(tid)
        size = int(getattr(whole.get(tid, t), "size_bytes", 0) or 0)
        if not size:
            return 0, 0
        sizes.append(size)
    return (sizes[0], sum(sizes[1:])) if sizes else (0, 0)


def rip_disc_at_once(cfg: Config, tools: Toolset, sc, titles: list, raw_dir: Path, extra: list[str],
                     ui: UI, added=lambda: ()) -> dict:
    """A series DVD: every title in one MakeMKV run, instead of one run per episode. MakeMKV checks the
    whole disc before each run (*How I Met Your Mother* season 6: ~9 minutes a time), so this saves that
    check for every episode but the first. The files are kept in sc.stats["at_once"] (title id -> file)
    for _rip_and_verify to take, each checked like a rip of its own; a title missing there, or whose
    file fails the check, is ripped by itself as before. Titles not wanted are deleted at once.
    added(): the titles you added meanwhile; they are in this run too, so their files are kept as well.
    Only when it pays and is safe: a DVD in a drive, two or more titles, every title's file name known
    and different, and room for all of them."""
    import shutil
    wanted = [t for t in titles if not isinstance(t, playlist.TitlePart) and not dvdifo.cut_short(t)]
    every = list(sc.info.titles)
    names = [t.output_file for t in every]
    if (not cfg.makemkv.dvd_one_run or sc.kind != "dvd" or not str(sc.source).startswith("disc:")
            or len(wanted) < 2 or not all(names) or len(set(names)) != len(names)):
        return {}
    need = sum(int(t.size_bytes or 0) for t in every)
    try:
        folder = Path(raw_dir)
        folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(folder).free < need + SPACE_MARGIN:
            log.info("No room to rip the whole disc at once (%.1f GB): ripping title by title", need / 1024 ** 3)
            return {}
    except OSError:
        return {}
    check_cancel(ui)
    log.info("Ripping all %d titles of '%s' in one MakeMKV run (MakeMKV checks the disc once, not before every "
             "episode); %d of them are wanted", len(every), sc.label, len(wanted))
    one_by_one = [t for t in titles if t not in wanted]
    ui.rip_sizes(need, sum(_rip_sizes(sc, one_by_one)))
    ui.rip_started(f"All {len(wanted)} titles in one go", 1, len(titles))
    before = sc.stats.get("read_errors", 0)
    with _read_retries(cfg, cfg.makemkv.read_retries):
        files, failed = makemkv.rip_all(tools.makemkvcon, sc.source, raw_dir, extra, on_progress=ui.rip_progress,
                                        stats=sc.stats, on_eta=getattr(ui, "rip_eta", None))
    if failed:
        log.warning("The one-run rip stopped (%s): what it finished is used, the rest is ripped title by title",
                    failed.splitlines()[0])
    if _skip_pressed(sc):                              # Skip for now during the one run: it only ends that run
        sc.stats["skip"].take()
        log.info("Skip for now during the one-run rip: going on title by title; press it again for a title")
    check_cancel(ui)
    by_name = {f.name: f for f in files}
    out = {}
    wanted += [t for t in added() if not isinstance(t, playlist.TitlePart) and not dvdifo.cut_short(t)
               and all(t.id != w.id for w in wanted)]
    for t in wanted:
        f = by_name.get(t.output_file)
        if f is not None and f.is_file():
            out[t.id] = f
    keep = set(out.values())
    for f in files:                         # not wanted (extras, play all) or not known by name: gone now
        if f not in keep:
            for side in [f, *f.parent.glob(f.name + ".*")]:
                side.unlink(missing_ok=True)
    log.info("One-run rip: %d of %d wanted titles ripped%s", len(out), len(wanted),
             f" ({sc.stats.get('read_errors', 0) - before} read errors)" if sc.stats.get("read_errors", 0) > before
             else "")
    sc.stats["at_once"] = out
    return out


def _take_at_once(cfg: Config, tools: Toolset, sc, title) -> tuple[Path, object] | None:
    """This title's file from the one-run rip, checked like a rip of its own; None to rip it by itself."""
    raw = (sc.stats.get("at_once") or {}).pop(title.id, None)
    if raw is None or not Path(raw).is_file():
        return None
    try:
        p = verify_probe(raw, cfg.languages, tools.mkvmerge, tools.ffprobe, f"rip of title {title.id}",
                         title.duration, rip_tolerance(sc.kind, title.duration))
    except VerifyError as exc:
        log.warning("Title %d from the one-run rip doesn't check out (%s): ripping it by itself", title.id, exc)
        for side in [Path(raw), *Path(raw).parent.glob(Path(raw).name + ".*")]:
            side.unlink(missing_ok=True)
        return None
    return Path(raw), p


def _rip_and_verify(cfg: Config, tools: Toolset, sc, title, raw_dir: Path, extra: list[str], ui: UI,
                    choice: tracks.TrackChoice | None = None) -> tuple[Path, tracks.TrackChoice | None]:
    check_cancel(ui)
    makemkv.log_track_plan(title, cfg)
    taken = _take_at_once(cfg, tools, sc, title)
    if taken is not None:
        raw, p = taken
    else:
        raw = _rip_with_retry(cfg, tools, sc, title, raw_dir, extra, ui)
        # stop before encoding if the rip is wrong (VerifyError propagates)
        p = verify_probe(raw, cfg.languages, tools.mkvmerge, tools.ffprobe, f"rip of title {title.id}",
                         title.duration, rip_tolerance(sc.kind, title.duration))
    found = p.tracks if p else None
    choice = tracks.check_against_file(tracks.fit_forced(choice, title, cfg.languages, found), found)
    if choice and choice.by_lines:
        check_cancel(ui)
        choice = tracks.apply_line_counts(choice, *subtitle_evidence(cfg, tools, raw))
    if sc.kind == "dvd":
        check_cancel(ui)
        choice = tracks.drop_empty_subtitles(choice, subcheck.vobsub_counts(tools.mkvmerge, raw))
    tracknames.mark_commentary(tools.mkvmerge, raw, tracks.streams_in_file(title, cfg.languages, found))
    return raw, choice


def _added_failed(tools: Toolset, sc, ui: UI, what: str, exc: Exception, raw_dir: Path, had: set,
                  result: RipResult) -> None:
    """A title you added couldn't be ripped: the disc's own titles are done, so the rip isn't failed for it. Its
    half file goes, and the disc is flagged. (Cancel, or the disc came out: raised as ever.)"""
    if ui.cancelled() or (isinstance(exc, makemkv.MakeMKVError) and _disc_came_out(tools, sc.source)):
        raise exc
    log.warning("%s, which you added, couldn't be ripped: %s", what, exc)
    for f in set(Path(raw_dir).iterdir()) - had:
        if f.is_file() and f.name != rawdir.MARKER:
            f.unlink(missing_ok=True)
    text = f"{what}, which you added, couldn't be ripped"
    result.flagged = f"{result.flagged}; {text}" if result.flagged else text


def _forget_at_once(sc) -> None:
    """Files of the one-run rip nobody took (you added a title and took it out again): gone."""
    for raw in (sc.stats.pop("at_once", None) or {}).values():
        for side in [Path(raw), *Path(raw).parent.glob(Path(raw).name + ".*")]:
            side.unlink(missing_ok=True)


def subtitle_evidence(cfg: Config, tools: Toolset, path: Path) -> tuple[dict | None, dict | None]:
    """(line counts, dub timing scores) of a rip's subtitles, for "best", "most" and "dub"."""
    if cfg.languages.duplicate_subtitles != "dub":
        counts = subcheck.line_counts(tools.mkvmerge, path)
        if counts == {}:                # a DVD: its (VobSub) subtitles are counted another way
            counts = subcheck.vobsub_counts(tools.mkvmerge, path)
        return counts, None
    from discrip import dubmatch
    try:
        reports = subcheck.check_file(tools.mkvmerge, path)
    except (subcheck.SubCheckError, OSError) as exc:
        log.warning("Could not read the subtitles of %s: %s", path.name, exc)
        return None, None
    counts = {r.number: r.lines for r in reports if r.read}
    if reports and not counts:
        counts = subcheck.vobsub_counts(tools.mkvmerge, path)
    return counts, dubmatch.timing_scores(tools.mkvmerge, path, reports)


def _step(ui: UI, status: str) -> None:
    """Say on the rip bar (and in the log) what runs now, for a step with no progress of its own."""
    log.info("%s", status)
    show = getattr(ui, "rip_step", None)        # a UI made before rip_step existed has none
    if show is not None:
        ui.rip_eta(None)
        show(status)


def what_piece(part, todo) -> str:
    """'episode 2 of 4' for a piece of a title cut into several."""
    n = sum(1 for p in todo if isinstance(p.title, playlist.TitlePart) and p.title.parent_id == part.parent_id)
    return f"part {part.index + 1} of {n}" if n else f"part {part.index + 1}"


def _rip_piece(cfg: Config, tools: Toolset, sc, part, todo, raw_dir: Path, extra: list[str], ui: UI,
               choice: tracks.TrackChoice | None, cut: dict, parts: dict | None = None)         -> tuple[Path, tracks.TrackChoice | None]:
    """A piece of a title that holds several episodes: the first piece rips the whole title once and
    cuts out every wanted piece; later pieces just pick up their file."""
    if part.parent_id not in cut:
        parent = sc.info.title(part.parent_id)
        mine = [p for p in todo if isinstance(p.title, playlist.TitlePart) and p.title.parent_id == part.parent_id]
        wanted = [p.title for p in mine]
        what = "film" if mine and all(getattr(p, "kind", "") == "film" for p in mine) else "episode"
        names = {p.title.id: getattr(p, "episode_title", "") or (getattr(p, "code", "") if what == "episode" else "")
                 for p in mine}
        log.info("Title %d holds %d %ss; ripping it once%s, then cutting it into one file per %s (each %s stays "
                 "whole)", parent.id, len(wanted), what, f" ({parent.source_file})" if parent.source_file else "",
                 what, what)
        makemkv.log_track_plan(parent, cfg)
        check_cancel(ui)
        # DVD: every subtitle track is ripped, whatever its language, so one tagged with the wrong
        # language (One Piece: the English subtitles are on the track tagged Japanese) can be found
        # by its contents; the ones you don't want are dropped when the title is cut
        all_subs = contextlib.nullcontext((extra, False))
        if sc.kind == "dvd" and tools.mkvmerge is not None:
            all_subs = makemkv.every_subtitle(cfg, tools.makemkvcon, extra)
        with all_subs as (rip_args, every_sub):
            whole = _rip_with_retry(cfg, tools, sc, parent, raw_dir, rip_args, ui)
        rawdir.keep(whole)                  # a whole rip survives a failed or cancelled cut: cut it again
        check_cancel(ui)
        n_what = f"{len(wanted)} {what}s"
        _step(ui, f"Checking the rip of title {parent.id} before it is cut into {n_what}…")
        try:
            probe = verify_probe(whole, cfg.languages, tools.mkvmerge, tools.ffprobe, f"rip of title {parent.id}",
                                 parent.duration, rip_tolerance(sc.kind, parent.duration), any_subtitles=every_sub)
        except VerifyError:
            rawdir.forget(whole)            # a wrong rip is not worth keeping
            raise
        if choice and choice.by_lines:      # count once on the whole title; every piece has the same tracks
            check_cancel(ui)
            _step(ui, f"Counting the subtitle lines of title {parent.id}…")
            cut[("lines", part.parent_id)] = subtitle_evidence(cfg, tools, whole)
        if sc.kind == "dvd":                # empty DVD subtitle tracks: counted once, on the whole title
            check_cancel(ui)
            _step(ui, f"Reading the DVD subtitles of title {parent.id}…")
            cut[("pictures", part.parent_id)] = subcheck.vobsub_counts(tools.mkvmerge, whole)
        if part.by_chapters:          # DVD: find the real cut points in the rip's chapters
            pieces = (parts or {}).get(part.parent_id) or wanted
            total = probe.duration if probe and probe.duration else parent.duration
            _step(ui, f"Finding the chapter marks to cut title {parent.id} into {n_what} at…")
            if not all(p.by_theme for p in pieces):
                playlist.place_on_chapters(pieces, tools.mkvmerge, whole, total,
                                           cfg.series.min_episode_seconds, cfg.series.max_episode_seconds)
            elif not _place_on_theme(cfg, ui, pieces, whole, total):
                wanted = _keep_whole(mine, part, total)
        if sc.kind == "dvd":
            _step(ui, f"Checking which subtitle tracks of title {parent.id} to keep…")
        subs = _dvd_subtitle_fixes(cfg, tools, sc, whole, probe.duration if probe else parent.duration, choice,
                                   every_sub, ui)
        check_cancel(ui)
        if subs is not None:          # the pieces' subtitles are renumbered: the counts above don't fit them
            cut[("pictures", part.parent_id)] = None
        try:
            ui.rip_eta(None)          # the rip's time left doesn't hold for the cut
            cut[part.parent_id] = playlist.split_title(tools.mkvmerge, whole, wanted, subs,
                                                       on_progress=ui.rip_progress, what=what, names=names)
        except playlist.SplitError:
            check_cancel(ui)          # Cancel stops mkvmerge too: say "cancelled", not "cut failed"
            raise
        check_cancel(ui)
        # the whole rip is deleted once every piece has passed its check (below): when one fails,
        # it is still there to cut again, without ripping the disc again
        cut[("whole", part.parent_id)] = (whole, set(cut[part.parent_id]))
    check_cancel(ui)
    piece = cut[part.parent_id][part.id]
    _step(ui, f"Checking {what_piece(part, todo)} of title {part.parent_id}…")
    try:
        p = verify_probe(piece, cfg.languages, tools.mkvmerge, tools.ffprobe,
                         f"piece {part.index + 1} of title {part.parent_id}", part.duration)
    except VerifyError:
        whole, _ = cut.get(("whole", part.parent_id), (None, None))
        if whole is not None and whole.exists():
            log.warning("The whole rip is kept at %s, so it can be cut again without ripping the disc", whole)
        raise
    whole, waiting = cut.get(("whole", part.parent_id), (None, set()))
    waiting.discard(part.id)
    if whole is not None and not waiting:
        whole.unlink(missing_ok=True)       # every wanted piece is its own, checked file now
    found = p.tracks if p else None
    if sc.kind != "dvd":                    # a DVD's subtitles were sorted out before the cut
        choice = tracks.fit_forced(choice, part, cfg.languages, found)
    choice = tracks.check_against_file(choice, found)
    if choice and choice.by_lines:
        choice = tracks.apply_line_counts(choice, *cut.get(("lines", part.parent_id), (None, None)))
    choice = tracks.drop_empty_subtitles(choice, cut.get(("pictures", part.parent_id)))
    tracknames.mark_commentary(tools.mkvmerge, piece, tracks.streams_in_file(part, cfg.languages, found))
    return piece, choice


def _place_on_theme(cfg: Config, ui: UI, pieces: list, whole: Path, total: float) -> bool:
    """Move the pieces of a title without chapter marks to where its episodes start, by the opening music.
    False when it can't be told."""
    from discrip import dubmatch, theme, vlcplay
    pieces = sorted(pieces, key=lambda p: p.index)
    vlc = vlcplay.find_vlc()
    if not vlc:
        return False

    def decode(start, seconds):
        check_cancel(ui)
        _step(ui, f"Listening for the opening music, to find where the {len(pieces)} episodes start…")
        return dubmatch.vlc_decode(vlc, whole, 1, start, seconds)
    cuts = theme.find_starts(decode, total, len(pieces), cfg.series.min_episode_seconds,
                             cfg.series.max_episode_seconds)
    if cuts is None:
        return False
    playlist.set_bounds(pieces, cuts, total)
    log.info("%s: episodes start at %s (by the opening music)", whole.name,
             ", ".join(fmt_duration(c) for c in [0.0, *cuts]))
    return True


def _keep_whole(mine: list, part, total: float) -> list:
    """It isn't clear where the episodes start: the title stays one file that holds them all, under the
    first one's plan; the others are dropped (merged). Returns the one piece."""
    first = next(p for p in mine if p.title is part)
    rest = [p for p in mine if p is not first]
    playlist.set_bounds([first.title], [], total)
    numbers = [n for p in mine for n in p.numbers]
    if numbers and len(numbers) > 1:
        first.episode, first.episode_last = min(numbers), max(numbers)
    first.episode_title, first.title_from = "", ""       # both names, from the season's list
    first.whole = True
    first.note = "one file with all its episodes: it isn't clear where they start"
    for p in rest:
        p.include, p.note = False, "in the first file: it isn't clear where the episodes start"
        p.merged = True
    log.warning("It isn't clear where the episodes start in this title: it is kept as one file (%s). Split it "
                "yourself if you want them apart", first.code)
    return [first.title]


def _dvd_subtitle_fixes(cfg: Config, tools: Toolset, sc, whole: Path, seconds: float | None,
                        choice: tracks.TrackChoice | None, every_sub: bool = False, ui: UI | None = None):
    """For a DVD title about to be cut: drop empty subtitle tracks and re-tag a mislabelled one
    (see playlist.subtitle_fixes). every_sub: the rip has every subtitle track of the disc, so
    the ones not in your languages (or this disc's extras) are dropped too. Returns what
    split_title needs, or None when nothing changes."""
    if sc.kind != "dvd" or tools.mkvmerge is None:
        return None
    try:
        subs = playlist.subtitle_lines(tools.mkvmerge, whole)
        if not subs and every_sub:      # not counted: still keep only the wanted languages
            subs = playlist.subtitle_tracks(tools.mkvmerge, whole)
    except (OSError, ValueError) as exc:
        log.info("Could not count the subtitle lines of %s: %s", whole.name, exc)
        if not every_sub:
            return None
        log.warning("Keeping every subtitle track of %s: the ones in other languages couldn't be sorted out",
                    whole.name)
        return None
    langs = cfg.languages
    subs, read_as, confirmed = _read_subtitle_languages(cfg, tools, whole, subs, seconds, ui)

    def choose(lang: str, candidates) -> int | None:
        names = ", ".join(f"track {s.id} (tagged {s.lang}, {s.lines} lines)" for s in candidates)
        log.info("The %s subtitles of %s are empty, and the line counts can't tell which track holds them: %s",
                 tracks.lang_name(lang), whole.name, names)
        answer = ui.ask_subtitle_language(lang, whole, candidates) if ui is not None else None
        if answer is None:
            log.warning("Nobody picked the %s subtitle track: the tracks are kept as they are tagged (%s)",
                        tracks.lang_name(lang), names)
        elif answer == playlist.NONE_OF_THEM:
            log.info("None of them holds the %s subtitles, you said: their tags are left as they are",
                     tracks.lang_name(lang))
        return answer

    keep, relabel = playlist.subtitle_fixes(subs, langs.own_subtitles(), (seconds or 0) / 3600,
                                            wanted=langs.subtitles if every_sub else None,
                                            keep_untagged=langs.keep_untagged, choose=choose,
                                            confirmed=confirmed)
    relabel = {**read_as, **relabel}
    if len(keep) == len(subs) and not relabel:
        return None
    floor = max(5, playlist.EMPTY_SUBS_PER_HOUR * (seconds or 0) / 3600)
    for s in subs:
        if s.id not in keep and 0 <= s.lines < floor:
            log.warning("Subtitle track %d (tagged %s) has only %d line(s): it is left out", s.id, s.lang, s.lines)
        elif s.id not in keep:
            log.info("Subtitle track %d (%s) is not one of your languages: it is left out", s.id, s.lang)
        elif s.id in relabel and s.id not in read_as:
            log.warning("Subtitle track %d is tagged %s but the %s track is empty: it holds the %s subtitles "
                        "(%d lines), so it is kept as %s", s.id, s.lang, relabel[s.id], relabel[s.id], s.lines,
                        relabel[s.id])
    if choice is not None:              # the subtitle numbering changes: keep every remaining subtitle
        choice.subtitles = None
        choice.by_lines = []
        langs = {s.id: relabel.get(s.id, s.lang) for s in subs if s.id in keep}
        choice.expected["subtitle"] = [langs[i] for i in keep]
    return keep, relabel


def _read_subtitle_languages(cfg: Config, tools: Toolset, whole: Path, subs: list, seconds: float | None,
                             ui: UI | None = None):
    """Read a sample of each subtitle track with lines as text (sublang) and believe the text over
    the tag. Returns (the tracks with their real languages, {track id: language read, where it
    differs from the tag}, ids whose language the text confirmed)."""
    from dataclasses import replace as _replace
    from discrip import sublang
    if not cfg.languages.check_subtitle_text or getattr(tools, "subtitleedit", None) is None or not subs:
        return subs, {}, set()
    floor = max(5, playlist.EMPTY_SUBS_PER_HOUR * (seconds or 0) / 3600)
    worth = {s.id for s in subs if s.lines >= floor or s.lines < 0}      # empty ones: nothing to read
    try:
        def on_track(done: int, total: int) -> None:
            if ui is not None:
                ui.rip_eta(None)
                ui.rip_progress(done / total if total else 1.0, f"Checking subtitle languages: {done} of "
                                f"{total} tracks read")

        guesses = sublang.check_tracks(tools.mkvmerge, tools.subtitleedit, whole, [(s.id, s.codec) for s in subs],
                                       seconds, only=worth, on_track=on_track)
    except (OSError, ValueError) as exc:
        log.info("Could not read the subtitles of %s as text: %s", whole.name, exc)
        return subs, {}, set()
    read_as, confirmed, out = {}, set(), []
    for s in subs:
        g = guesses.get(s.id)
        tag = norm_lang(s.lang) if s.lang not in ("", "und") else ""
        if g is None or g.lang is None:
            out.append(s)
        elif g.lang == sublang.NOT_LATIN:
            if tag in sublang.WORDS:
                log.warning("Subtitle track %d is tagged %s, but its text is not in Latin letters: the tag is "
                            "left as it is; check it", s.id, tracks.lang_name(tag))
            else:
                confirmed.add(s.id)
            out.append(s)
        elif g.lang != tag:
            log.warning("Subtitle track %d is tagged %s, but it reads as %s: it is kept as %s", s.id,
                        tracks.lang_name(tag or "und"), tracks.lang_name(g.lang), tracks.lang_name(g.lang))
            read_as[s.id] = g.lang
            confirmed.add(s.id)
            out.append(_replace(s, lang=g.lang))
        else:
            confirmed.add(s.id)
            out.append(s)
    return out, read_as, confirmed


def _track_fields(choice: tracks.TrackChoice | None) -> dict:
    if choice is None:
        return {}
    log.info("Encode will keep %s", choice.summary())
    return {"audio_tracks": choice.audio, "subtitle_tracks": choice.subtitles}


def _library_answers(cfg: Config, ui: UI) -> bool:
    """Before the disc is touched: is the library there? Nobody to ask, or yes: rip anyway."""
    from discrip import libcheck
    silent = libcheck.silent_folders(cfg)
    if not silent:
        return True
    where = " and ".join(map(str, silent))
    log.warning("The library doesn't answer: %s", where)
    return ui.confirm(f"The library folder doesn't answer: {where}. Is the drive or the NAS on? Finished files can't "
                      "be put there until it is back. Rip the disc anyway?", default=True) is not False


def _scratched_last(sc, items: list, title_of) -> list:
    """What the read test found a bad spot in is ripped after everything else."""
    from discrip import readtest
    whole = {t.id: t for t in sc.info.titles}
    titles = [title_of(x) for x in items]
    order = readtest.last(titles, sc.stats.get("bad_files") or set(),
                          lambda t: whole.get(t.parent_id, t) if isinstance(t, playlist.TitlePart) else t)
    if [t.id for t in order] == [t.id for t in titles]:
        return items
    log.info("The drive reads a spot of title %s badly: it is ripped after the others", order[-1].id)
    return [items[next(i for i, t in enumerate(titles) if t is o)] for o in order]


def _read_test(cfg: Config, sc, ui: UI) -> bool:
    """A disc in a drive is read here and there before it is ripped (readtest.py). False: it has bad spots
    and you want to clean it first."""
    if not cfg.behavior.read_test or not str(sc.source).startswith(("disc:", "dev:")) or sc.mount is None:
        return True
    from discrip import readtest
    ui.rip_eta(None)
    test = readtest.run(sc.mount, on_progress=ui.rip_progress, cancelled=ui.cancelled)
    check_cancel(ui)
    if not test.told:
        log.info("Read test: it can't tell anything about this disc")
        return True
    log.info("Read test: %d places read in %.0f s, %s", test.spots, test.seconds,
             f"{len(test.bad)} of them badly" if test.bad else "all fine")
    if test.ok:
        return True
    sc.stats["bad_files"] = test.files
    answer = ui.confirm(f"The drive had trouble reading '{sc.label}' at {len(test.bad)} of {test.spots} places, near "
                        f"{readtest.where(test.bad)}. Wiping it with a soft cloth, from the middle outwards, often "
                        "helps. Rip it anyway? (No = clean it first)", default=True)
    if answer is False:
        log.info("'%s' not ripped: clean it, put it back in and press Rip disc", sc.label)
        return False
    log.warning("'%s' has places the drive reads badly: the rip may be slow or stop", sc.label)
    return True


def lost_question(sc) -> str:
    """The question when a scan lost titles to a spot the drive couldn't read (see makemkv.lost_titles)."""
    long = [d for d in sc.lost if d >= 10 * 60]
    lengths = ", ".join(fmt_duration(d) for d in (long or sc.lost)[:8])
    what = (f"{len(long)} title(s) of an episode's or film's length ({lengths})" if long
            else f"{len(sc.lost)} short title(s) ({lengths})")
    return (f"The drive couldn't read part of '{sc.label}' while it was scanned, so MakeMKV lost {what} it had "
            f"found on the disc; only {len(sc.info.titles)} title(s) are left.\n\n"
            f"Clean the disc: take it out, wipe it with a soft cloth from the middle outwards, put it back in and "
            f"press Rip to scan it again. If all {len(sc.info.titles) + len(sc.lost)} titles show up then, rip as "
            f"usual.\n\nRip only what was found anyway?")


def _name_kind(cfg: Config, label: str) -> tuple[str, str]:
    """What the disc's name says: ("tv", "movie" or "", why)."""
    kind, why = series.name_kind(label, cfg.tmdb.api_key)
    if not kind:                         # TMDB doesn't know the name either: IMDb
        from discrip import lookup
        for name in series.show_variants(label):
            kind, why = lookup.imdb_kind(cfg, name)
            if kind:
                break
    return kind, why


def _what_kind(cfg: Config, sc, session, requested: str):
    """Film or series? Returns (guess, the config to rip a series with, the short episodes' limit or 0)."""
    kind, why = ("", "")
    if requested not in ("movie", "series") and not (sc.db and sc.db.media_type) and session is None:
        kind, why = _name_kind(cfg, sc.label)
    limit = 0 if sc.db else series.short_episode_limit(sc.info, cfg.series)      # a disc of 6-minute cartoons
    short = replace(cfg, series=replace(cfg.series, min_episode_seconds=limit)) if limit else cfg
    if session is not None and any(session.episode_runtimes):      # a mini-series: its parts are long
        longest = int(max(session.episode_runtimes) * 63) + 60
        if longest > short.series.max_episode_seconds:
            short = replace(short, series=replace(short.series, max_episode_seconds=longest))
    if requested == "auto" and session is None and not sc.db and kind != "movie":
        from discrip import whatkind
        mini = whatkind.mini_series(cfg, sc.info)
        if mini:
            return mini[0], replace(short, series=replace(short.series, max_episode_seconds=max(
                mini[1], short.series.max_episode_seconds))), limit
    guess = series.detect_mode(sc.info, sc.db, short.series if kind == "tv" or session else cfg.series, requested, session_active=session is not None,
                               name_kind=kind, name_reason=why,
                               session_labels=[d.get("label", "") for d in session.discs.values()] if session else (),
                               show=session.show if session else "")
    if session is not None and guess.mode == "series" and requested == "auto" and not _unnamed(sc):
        from discrip import whatkind
        guess = whatkind.film_meanwhile(cfg, sc, session) or whatkind.maybe_film(short, sc, session, guess)
    return guess, short, limit


_NO_NAME_RE = re.compile(r"(?i)^(?:dis[ck]|dvd|video|vol(?:ume)?|title|untitled|unnamed|no|name|label|new|logical|id|"
                         r"blu|ray|bluray|bdmv|bdrom|rom|season|part|side|the|series|movie|film|pal|ntsc|[a-z]|bd|cd|us|uk|eu|"
                         r"\d{0,2}|\d{5,}|(?=.*[a-z]).*\d.*)$")          # '300' and '1917' are films


def _unnamed(sc) -> bool:
    """The disc's text names nothing ('', 'DISC_2', 'DVD_VIDEO', 'S1_D3', 'G51_52495D2') and TheDiscDB doesn't know it."""
    return not (sc.db and sc.db.media_title) and all(_NO_NAME_RE.match(w) for w in re.split(r"[\W_]+", sc.label or ""))


def _something_else(cfg: Config, sc, session) -> str:
    """Start a series: what the disc is ("the film 'Alien'") when it isn't one of the series; "" when it is, or
    when only you can say: that is asked as after a press on Rip disc. A disc the drive read badly may miss its
    episodes, so its titles say nothing about it being a film."""
    name = (sc.db.media_title if sc.db else "") or sc.label
    if not sc.lost:
        guess, _, _ = _what_kind(cfg, sc, session, "auto")
        if guess.mode == "movie" and (session or not guess.confirm):
            return f"{'maybe a film' if guess.confirm else 'the film'} '{name}'"
    if session is None:
        return ""
    if sc.db and sc.db.media_type and sc.db.media_title:
        return "" if series.same_show(sc.db.media_title, session.show) else f"the series '{name}'"
    labels = [d.get("label", "") for d in session.discs.values()]
    if series.same_box(sc.label, labels, session.show) \
            or any(series.same_show(v, session.show) for v in series.show_variants(sc.label)):
        return ""
    if _unnamed(sc) or _name_kind(cfg, sc.label)[0] != "tv":        # 'DISC_2' names no show
        return ""
    found = series.known_show(sc.label, cfg.tmdb.api_key, cfg)
    return "" if series.same_show(found, session.show) else f"the series '{found}'"


def rip_disc(cfg: Config, tools: Toolset, queue: EncodeQueue | None, opts: RipOptions, ui: UI,
             db_client: TheDiscDB | None = None) -> RipResult:
    from discrip import power, rawdir, ripmark
    source = opts.source or cfg.makemkv.drive
    if opts.resume is None:
        opts = replace(opts, resume={})
    with power.keep_awake(cfg.behavior.keep_awake), ripmark.ripping(cfg.state_dir, source):
        rawdir.clean_stale(cfg.paths.rip_dir, queue)       # left by a rip that was killed before it finished
        while True:
            try:
                with rawdir.tracking(queue):               # this rip's folder, if it stops before it's done
                    return _rip_disc(cfg, tools, queue, opts, ui, db_client)
            except makemkv.MakeMKVError as exc:
                if getattr(exc, "disc_out", False) or ui.cancelled() or not _disc_came_out(tools, source):
                    raise
                log.warning("The disc came out of the drive in the middle of the rip (%s)", exc)
                if not _disc_back(cfg, tools, source, ui):
                    exc.disc_out = True                    # asked once, also when a rip runs inside a rip
                    raise
                log.info("The disc is back: going on with the titles that are left")


def _disc_came_out(tools: Toolset, source: str) -> bool:
    """The rip stopped because its disc isn't in the drive any more (not because of a scratch)."""
    try:
        drive = identify.resolve_drive(tools.makemkvcon, source)
    except Exception as exc:  # noqa: BLE001 - the rip's own error is what counts
        log.info("Couldn't ask the drive whether the disc is still in: %s", exc)
        return False
    return drive is not None and not drive.has_disc


DISC_BACK_WAIT = 120        # seconds the drive gets to load the disc after you said it is back


def _disc_back(cfg: Config, tools: Toolset, source: str, ui: UI) -> bool:
    question = ("The disc came out before the rip was done. Put it back in and press Yes: DiscRip goes on with the "
                "titles that are left. (No = stop here; what is ripped is kept.)")
    while ui.confirm(question, default=False) is True:
        until = time.monotonic() + DISC_BACK_WAIT
        while time.monotonic() < until and not ui.cancelled():
            drive = identify.wait_for_disc(tools.makemkvcon, source,
                                           identify.resolve_drive(tools.makemkvcon, source), ui.rip_progress)
            if drive is None or drive.has_disc:
                return True
            if drive.state == DRIVE_EMPTY_OPEN:            # the tray is still open: ask again
                break
            time.sleep(2)
        if ui.cancelled():
            return False
        question = "The drive doesn't see a disc yet. Put it back in and press Yes to go on. (No = stop here.)"
    return False


def _rip_disc(cfg: Config, tools: Toolset, queue: EncodeQueue | None, opts: RipOptions, ui: UI,
              db_client: TheDiscDB | None = None) -> RipResult:
    tools.require("makemkvcon")
    source = opts.source or cfg.makemkv.drive
    if cfg.imdb.enabled:                 # downloads in the background while the disc is scanned
        from discrip import imdb
        imdb.ensure_index(cfg.cache_dir)
    if opts.extra_languages:
        cfg = replace(cfg, languages=cfg.languages.with_extra(opts.extra_languages))
        log.info("This disc also keeps: %s (one time)", describe_extra(opts.extra_languages))
        if cfg.makemkv.selection_rule:
            log.warning("[makemkv] selection_rule is set by hand, so MakeMKV won't pick up %s; only the encode "
                        "will. Clear selection_rule to rip them too.", describe_extra(opts.extra_languages))
    if not opts.read_tested and not _library_answers(cfg, ui):
        return RipResult("", skipped="the library doesn't answer")
    retry_with = None
    with _rip_slot(queue, cfg), makemkv.language_rule(cfg, tools.makemkvcon) as extra:
        sc = identify.scan(cfg, tools.makemkvcon, source, extra, db_client, on_progress=ui.rip_progress)
        ui.disc_details({"format": disc_format(sc), "disc_kind": sc.kind, "titles": list(sc.info.titles), "langs": cfg.languages})
        if opts.series_only:                             # once: the rip may start over with another language
            opts = replace(opts, series_only=False)
            store = series.SessionStore(cfg.state_dir)
            session = store.active()
            other = _something_else(cfg, sc, session)
            unnamed = session is not None and _unnamed(sc)
            answer = ui.ask_other_disc(other, session.show if session else "", unnamed) if other else "same"
            if answer == "new":
                log.info("'%s' is %s: started as something new.", sc.label, other)
                opts = replace(opts, mode="auto")
                if session and other.startswith("the series"):       # another show; a film leaves the series be
                    store.end()
            elif answer != "same" or (other and not unnamed):
                show = session.show if session else "the series"
                log.info("'%s' is %s: not ripped. Put the next disc of %s in.", sc.label, other, show)
                return RipResult(sc.label, send_back=True, skipped=f"{sc.label}. Put the next disc of {show} in")
            elif other:
                opts = replace(opts, mode="series", same_series=True)
        if sc.lost and ui.confirm(lost_question(sc), default=False) is not True:
            log.info("'%s' wasn't read fully: nothing ripped. Clean the disc and scan it again.", sc.label)
            return RipResult(sc.label, flagged="the disc couldn't be read fully",
                             skipped="the drive couldn't read part of the disc: clean it and scan it again")
        if not opts.read_tested and not _read_test(cfg, sc, ui):
            return RipResult(sc.label, skipped="the disc needs cleaning first")
        opts = replace(opts, read_tested=True)
        if opts.skip_title is not None:
            opts.skip_title.take()                     # a Skip pressed while the disc was scanned: not for a title
            sc.stats["skip"] = opts.skip_title
        other = missing_audio_languages(cfg, sc)
        if other:
            answer = ui.confirm(f"'{sc.label}' has no {'/'.join(cfg.languages.audio)} audio, only "
                                f"{', '.join(other)}. Keep the {', '.join(other)} audio for this disc?")
            if answer is not False:          # yes, or nobody to ask: a rip without sound would fail anyway
                retry_with = other
                why = f"No {'/'.join(cfg.languages.audio)} audio on '{sc.label}'"
        elif not opts.extra_languages:            # (languages picked for this disc already: no box)
            show = show_session_for(cfg, sc)          # a show: your answer on its other discs counts
            picked = _ask_other_language(cfg, ui, sc, show.language_answer if show else None)
            if picked is not None:
                opts = replace(opts, language_answer=picked)
            if picked:
                retry_with = picked
                why = f"'{sc.label}': you also keep {describe_extra(picked)}"
    if retry_with:
        log.info("%s: ripping it with %s audio too", why, ", ".join(retry_with))
        return rip_disc(cfg, tools, queue, replace(opts, extra_languages=list(opts.extra_languages) + retry_with),
                        ui, db_client)
    with _rip_slot(queue, cfg), makemkv.language_rule(cfg, tools.makemkvcon) as extra:
        store = series.SessionStore(cfg.state_dir)
        session = store.active()
        guess, short, limit = _what_kind(cfg, sc, session, opts.mode)
        if opts.mode == "auto" and session is None and not sc.db and not opts.titles:
            from discrip import shorts, whatkind
            films = shorts.series_of_shorts(cfg, sc) if guess.confirm or guess.mode == "series" else []
            if films and "names a season" not in guess.reason:
                opts = replace(opts, shorts=films)
                guess = series.ModeGuess("movie", False, "its titles are short films, each with its own name")
            guess = whatkind.settle(short, sc.info, guess, lambda: _which_season(
                short, sc, series.known_show(sc.label, cfg.tmdb.api_key, cfg)))
        mode = guess.mode
        if guess.confirm:
            other = "movie" if mode == "series" else "series"
            answer = ui.confirm(f"This disc looks like a {mode} ({guess.reason}). Rip it as a {mode}? "
                                f"(no = {other})")
            if answer is False:
                mode = other
        log.info("Ripping '%s' as a %s (%s)", sc.label, mode, guess.reason)
        if mode == "series":
            if limit:
                log.info("'%s' holds short episodes: titles from %s on count as episodes", sc.label, fmt_duration(limit))
            result = _rip_series(short, tools, queue, opts, ui, sc, extra, store, session, db_client)
            if result.skipped == "cancelled in review":
                store.back_to(session)
            return result
        return _rip_movie(cfg, tools, queue, opts, ui, sc, extra)


# --------------------------------------------------------------------------- movie

def find_other_films(cfg, ui, sc, pick, main_name: str) -> list[Film]:
    """A double feature: feature-length titles with none of the main film's video. Each one is
    asked about ("rip it as its own film?" and its name); with nobody to ask it is ripped as its
    own film anyway and flagged, so no film is lost."""
    if not pick.titles or pick.source == "override":
        return list(pick.films)
    main = pick.titles[0]
    films = list(pick.films)
    have = {f.title.id for f in films}
    by_id = {c.title.id: c for c in pick.candidates}
    main_c = by_id.get(main.id)
    picked = [t for t in pick.titles[1:] if is_other_film(main, t)          # "several cuts" that aren't
              and not (t.id in by_id and extra_reason(by_id[t.id], main_c))]
    found = picked + [t for t in other_films(main, pick.candidates) if t not in pick.titles]
    for t in found:
        if t.id in have:
            continue
        answer = ui.confirm(f"Title {t.id} ({fmt_duration(t.duration)}) on '{sc.label}' has none of "
                            f"{main_name}'s video. Is it another film (not an extra)? Rip it as its own film?")
        if answer is False:
            continue
        name = ui.ask_text(f"Name of the film in title {t.id} ({fmt_duration(t.duration)}), "
                           f"e.g. Aliens (1986)") if answer else None
        film = Film(t)
        if name and name.strip():
            _, film.name, film.year = movie_name(cfg.behavior.naming, override=name.strip())
            film.year = film.year or _year_for(cfg, film.name, t.duration)
        else:
            film.flag = f"title {t.id} looks like a second film on the disc: give it its name (Rename...)"
        log.info("Title %d (%s) is another film on the disc: %s", t.id, t.source_file, film.name or "not named")
        films.append(film)
        have.add(t.id)
        if t in pick.titles:
            pick.titles.remove(t)
    if films and pick.source == "ambiguous" and len(pick.titles) == 1:
        pick.flagged = ""                     # the "cuts" were separate films: nothing left to decide
    pick.films = films
    return films


def backup_name(cfg, sc, pick, ui=None):
    """TheDiscDB doesn't know the disc: the film's real name and year from TMDB, then IMDb, by the
    disc's name, checked against the main title's length. None when nothing fits. With `ui` you're asked
    when it isn't sure (filmguess: three guesses with posters)."""
    from discrip import lookup
    query = clean_label(sc.label)
    duration = pick.titles[0].duration if pick.titles else None
    found = lookup.find_movie(cfg, query, duration)
    glued = series.show_variants(sc.label)[1:]       # 'ALIENUS': a region code glued to the name
    if not found and glued:
        found = lookup.find_movie(cfg, glued[0], duration)
        if found and found.clue == "name":
            found.clue = "region"
    letters = label_initials(sc.label)               # 'JD_MTM_EURO': Jeff Dunham: Minding the Monsters
    if not found and letters:
        found = lookup.find_by_initials(cfg, letters, duration)
        if found:
            log.info("The disc name %r reads as initials (%s): %s (%s) has them and the length fits; "
                     "not right? Wrong film? picks another", sc.label, letters, found.name, found.year or "?")
    if found:
        log.info("Name from %s: %s (%s)%s", found.source, found.name, found.year or "year unknown",
                 f", {found.minutes} min" if found.minutes else "")
    elif query:
        log.info("TMDB/IMDb know no film called %r of this length%s", query, "" if ui else ": named after the disc")
    if ui is not None:
        from discrip import filmguess
        found = filmguess.settle(cfg, ui, sc, found, duration, _disc_key(sc))
    return found


EDITION_CHOICES = ("Standard Cut", "Theatrical Cut", "Cinematic Cut", "Director's Cut", "Extended Cut",
                   "Alternative Cut")


def suggest_edition(known: str, first: bool, shortest: bool = False) -> str:
    """The choice a version starts on in the question: TheDiscDB's name put in a choice's words when it
    is one ("Theatrical Release" -> Theatrical Cut), else TheDiscDB's own name. When TheDiscDB knows
    nothing: the clearly shortest of the cuts is the Theatrical Cut (cuts added later make a film longer)
    and the others Director's Cut; cuts of about the same length are Standard Cut, then Director's Cut."""
    k = (known or "").casefold()
    for word, choice in (("director", "Director's Cut"), ("extended", "Extended Cut"), ("theatrical", "Theatrical Cut"),
                         ("cinema", "Cinematic Cut"), ("alternat", "Alternative Cut"), ("standard", "Standard Cut")):
        if word in k:
            return choice
    if known and known.strip():
        return known.strip()
    if shortest:
        return "Theatrical Cut"
    return "Standard Cut" if first else "Director's Cut"


CUT_DIFFERENCE = 120        # seconds: cuts closer than this in length aren't told apart by their length


def name_editions(ui, display: str, titles: list, editions: dict[int, str]) -> dict[int, str]:
    """A film ripped as more than one title (several cuts): ask what each version is (Standard Cut,
    Director's Cut, ... or a name you type) and in which order Jellyfin should list them. The order
    goes into the names, '1. Standard Cut', '2. Director's Cut': Jellyfin sorts a film's versions by
    name and plays the first. Every file starts with the folder's whole name (plan_movie_outputs).
    Nobody to ask (Watch): TheDiscDB's names, or the first title is the standard version and the rest
    are 'title N'."""
    if len(titles) < 2:
        return editions
    lengths = [t.duration or 0 for t in titles]
    shortest = min(titles, key=lambda t: t.duration or 0) \
        if max(lengths) - min(lengths) >= CUT_DIFFERENCE and not any(editions.get(t.id) for t in titles) else None
    suggested = {t.id: suggest_edition(editions.get(t.id, ""), i == 0 and shortest is None, t is shortest)
                 for i, t in enumerate(titles)}
    answer = ui.ask_editions(display, titles, suggested)
    if not answer:
        return editions
    order = sorted(titles, key=lambda t: (answer.get(t.id, ("", 99))[1], titles.index(t)))
    out = dict(editions)
    for n, t in enumerate(order, 1):
        label = (answer.get(t.id, ("", 0))[0] or "").strip() or f"title {t.id}"
        out[t.id] = f"{n}. {label}"
        log.info("%s: title %d is version %s", display, t.id, out[t.id])
    return out


def _rip_though_there(cfg, queue, ui, sc, pick, name, year, display) -> bool:
    """A film you have already, on your server or in the Movies folder: True when this disc is ripped anyway."""
    from discrip import serverfilms
    ripped = ripped_before(queue, _disc_key(sc))
    if ripped and not all(title_key(t) in ripped for t in pick.titles):
        return True                                          # this disc was begun before: it goes on
    if serverfilms.source(cfg):
        ui.rip_step("Looking at the films on your server")
    kinds, where = serverfilms.have(cfg, name, year,
                                    series.tmdb_info(cfg.tmdb.api_key, "movie", name, year)[2])
    question = serverfilms.question(display, kinds, where, sc.kind)
    if kinds and not question:
        log.info("You have %s from DVD %s; this Blu-ray is better", display, where)
    return not question or ui.confirm(question, False) is not False


def _film_extra(cfg, sc, title, outputs: list, done: set, folder, film: str) -> dict | None:
    """A title you added on a film disc: an extra, in the film's own Extras folder (where Jellyfin shows it with the
    film). Named as on TheDiscDB, else "Title 5". None: it is ripped already, or not on the disc."""
    same = [t for t in sc.info.titles if title_key(t) == title_key(title)]
    there = next((t for t in same if t.id == title.id), same[0] if same else None)  # (another scan: the disc came out)
    if there is None or not outputs or title_key(there) in done or any(o["title"].id == there.id for o in outputs):
        log.info("Title %s, which you added, is not ripped: %s", title.id,
                 "it isn't on the disc" if there is None else "it is ripped already")
        return None
    main = outputs[0]
    db = match_db_titles(sc.info, sc.db).get(there.id) if sc.db else None
    name = (db.item_title if db else "") or f"Title {there.id}"
    folder = Path(folder) if folder else Path(main["dst"]).parent
    taken = {Path(o["dst"]) for o in outputs}
    dst = folder / "Extras" / f"{safe_name(name)}{Path(main['dst']).suffix}"
    if dst in taken or dst.exists():
        name = f"{name} ({there.id})"
        dst = dst.with_name(f"{safe_name(name)}{dst.suffix}")
    log.info("Title %d, which you added, becomes an extra: %s", there.id, dst)
    return dict(title=there, dst=dst, display=f"{film} - {name}", name=main["name"], year=main["year"],
                original=main["original"], title_tag="", flag="", note=main["note"], added=True,
                label=f"{main['display']} - {name}")


def _rip_movie(cfg, tools, queue, opts, ui, sc, extra) -> RipResult:
    from discrip import shorts
    # a disc of short films only (Pixar Short Films Collection): every short is a film of its own
    coll = None if opts.titles else shorts.collection(cfg, sc, known=opts.shorts)
    if coll is None:
        try:
            pick = identify.choose(cfg, sc, override=opts.titles, ask=ui.ask_titles)
        except TitlePickError:
            coll = None if opts.titles else shorts.collection(cfg, sc, force=True)
            if coll is None:
                raise
    if coll is not None:
        pick = Pick([], "shorts", coll.name, coll.year, films=coll.films)
    from discrip import filmbox, filmguess, sure
    db = sc.db
    clues, clue = filmguess.Clues(cfg.state_dir), "shorts" if coll is not None else "before"
    if opts.name:
        clue = filmguess.YOU
        clues.named(_disc_key(sc), clue, opts.name)
    elif pick.source == "known" and pick.name:
        saved = KnownDiscs(cfg.state_dir / "known_discs.json").get(sc.content_hash, sc.label) or {}
        clue = clues.clue(_disc_key(sc)) or {"wrong film": filmguess.YOU, "thediscdb": "thediscdb"}.get(
            saved.get("source"), "before")
    elif db and db.media_title:
        clue = "thediscdb"
    name, name_year = pick.name or (db.media_title if db else ""), pick.year or (db.year if db else None)
    if not name and not opts.name:
        found = backup_name(cfg, sc, pick, ui)
        if found:
            name, name_year, clue = found.name, found.year, found.clue
    if name and not opts.name:           # TheDiscDB's name, or one saved for the disc, in Japanese letters
        from discrip.lookup import _langs
        name = series.readable_name(cfg.tmdb.api_key, "movie", name, name_year, _langs(cfg))
    display, title_name, year = movie_name(cfg.behavior.naming, override=opts.name, year_override=opts.year,
                                           db_name=name, db_year=name_year, label=sc.label)
    name_later = {}
    if not name and not opts.name and cfg.tmdb.api_key and len(pick.titles) == 1:
        from discrip import nameslater
        if not nameslater.answers(cfg):
            log.info("TMDB doesn't answer now: the film goes by the disc's name, and gets its right name when TMDB is "
                     "back")
            name_later = {"display": display, "query": clean_label(sc.label)}
    from discrip import filmlength
    length = filmlength.check(cfg, sc, pick, title_name, year, queue, display)   # TMDB's runtime vs the title
    box = filmbox.load(cfg).get("name", "") if clue == filmguess.BOX else ""
    how_sure = sure.film(clue, named=bool(name or opts.name), minutes=round(length.runtime / 60) or None,
                         seconds=pick.titles[0].duration if pick.titles else None, short=length.verdict == "short",
                         doubted=clues.doubted(clue), box=box)
    log.info("How sure is the name? %s", how_sure.text)
    if title_name and year and pick.source != "shorts" and length.verdict != "part2" and not opts.have_asked:
        opts.have_asked = True
        if not _rip_though_there(cfg, queue, ui, sc, pick, title_name, year, display):
            log.info("'%s' isn't ripped: you already have %s", sc.label, display)
            return RipResult(sc.label, "movie", skipped=f"you already have {display}")
    if opts.film_only and pick.source != "shorts":
        log.info("Film only: nothing else is ripped from '%s'", sc.label)
        films = pick.films = []
    else:
        films = find_other_films(cfg, ui, sc, pick, title_name or display)
    if pick.source not in ("override", "shorts") and not opts.film_only:     # a bonus short film (Paperman on Wreck-It Ralph)
        films += shorts.short_films(cfg, ui, sc, pick, title_name, year,
                                    {t.id for t in pick.titles} | {f.title.id for f in films})
    done = ripped_before(queue, _disc_key(sc))
    every = pick.titles + [f.title for f in films]
    already = [t for t in every if title_key(t) in done]
    if already and len(already) < len(every):
        answer = ui.confirm(f"{len(already)} of {len(every)} titles of '{sc.label}' are already ripped "
                            f"(was the rip interrupted?). Rip only the missing ones?")
        if answer is not False:
            log.info("Resuming '%s': skipping title(s) %s, already ripped", sc.label,
                     ", ".join(str(t.id) for t in already))
            pick.titles = [t for t in pick.titles if title_key(t) not in done]
            films = [f for f in films if title_key(f.title) not in done]
    editions = {}
    if db:
        for tid, dt in match_db_titles(sc.info, db).items():
            editions[tid] = edition_label(dt.item_title, db.media_title, db.year)
    editions = name_editions(ui, display, pick.titles, editions)
    n_films = (1 if pick.titles else 0) + len(films)       # a collection of shorts has no main film
    note = f"film 1 of {n_films}" if films else ""
    ui.disc_identified(title_name or display, year, "movie", note)
    ui.disc_details({"found": "TheDiscDB" if db else "TMDB / IMDb" if year else "the disc's name",
                     "sure": how_sure.word, "sure_why": how_sure.why})
    preset_file, preset_name = cfg.handbrake.movie_preset(sc.kind)
    ext = handbrake.output_ext_for(cfg.handbrake.output_ext, preset_file, preset_name)

    # a collection's shorts are gathered in one folder: Movies/Pixar Short Films Collection - Volume 1/Luxo Jr. (1986)/
    coll_dir = Path(cfg.paths.output_dir) / safe_name(display) if pick.source == "shorts" else None

    def film_outputs(display, title_name, year, titles, editions, flag, note, tmdb_id=None, base=None):
        original, original_title, found_id = series.tmdb_info(cfg.tmdb.api_key, "movie", title_name, year,
                                                              tmdb_id) if cfg.tmdb.api_key and title_name \
            else ("", "", None)
        tag = f"{display} — {original_title}" if differs(original_title, title_name) else ""
        folder_tag = id_tag(cfg.behavior.folder_ids, found_id,
                            film_imdb_id(cfg, title_name, year, found_id)) if title_name else ""
        from discrip import xxx
        adult = series.is_adult(found_id) and xxx.warning_video(cfg) is not None
        if adult:
            log.info("TMDB marks %s \"adult\": the XXX warning is joined onto its start after the encode",
                     title_name)
        return [dict(title=t, dst=dst, display=display, name=title_name, year=year, original=original,
                     title_tag=tag, flag=flag, note=note, tmdb_id=found_id, xxx=xxx.WANTED if adult else "")
                for t, dst in plan_movie_outputs(base or cfg.paths.output_dir, display, ext, titles, editions,
                                                 folder_tag)]

    outputs = film_outputs(display, title_name, year, pick.titles, editions, pick.flagged, note)
    if outputs and name and how_sure.word != sure.GUESS:       # the other films of its box may be next
        filmbox.remember(cfg, outputs[0]["tmdb_id"], _disc_key(sc), sc.label)
    for o in outputs:
        o["sure"] = how_sure.text
    split = {}                                     # a film on two discs: part1 / part2 of one file
    if length.verdict in ("part1", "part2") and len(outputs) == 1:
        if length.verdict == "part1":
            whole, n = outputs[0]["dst"], 1
        else:
            whole, n = Path(length.first.whole), 2
            if queue is not None:
                queue.update(length.first, parts=2)
        outputs[0]["dst"] = filmlength.part_path(whole, n)
        outputs[0]["note"] = length.note
        split = dict(part=n, parts=2, whole=str(whole))
    for n, f in enumerate(films, 2 if pick.titles else 1):
        if f.name:
            f_display = format_name(cfg.behavior.naming, f.name, f.year)
        else:
            f_display = safe_name(f"{title_name or display} - title {f.title.id}")
        outputs += film_outputs(f_display, f.name, f.year, [f.title], {}, f.flag, f"film {n} of {n_films}",
                                f.tmdb_id, coll_dir)
    flags = [pick.flagged] + [f.flag for f in films]
    result = RipResult(sc.label, "movie", flagged="; ".join(x for x in flags if x))
    chooser = tracks.TrackChooser(cfg.languages, ui.ask_tracks, subtitles=opts.subtitle_pick)
    choices = {o["title"].id: chooser.choose(o["title"], o["original"]) for o in outputs}   # ask before ripping starts
    outputs = _scratched_last(sc, outputs, lambda o: o["title"]) if not split else outputs
    raw_dir = _raw_dir(cfg, sc.label)
    log.info("Name: %s", "; ".join(dict.fromkeys(o["display"] for o in outputs)) or display)
    log.info("HandBrake preset for this %s: %r (.%s)", {"dvd": "DVD", "bluray": "Blu-ray"}.get(sc.kind, "disc"),
             preset_name, ext)
    shown = (title_name or display, year)
    single = len(outputs) == 1
    adds = opts.add_titles or AddTitles()
    adds.begin()
    ui.disc_details({"film_titles": [o["title"].id for o in outputs]})
    i = 0
    while True:
        i += 1
        if i > len(outputs):                  # the disc's own titles are done: what you added
            item = adds.take()
            if item is None:
                break
            extra_of = _film_extra(cfg, sc, item.title, outputs, done, coll_dir, title_name or display)
            if extra_of is None:
                i -= 1
                continue
            outputs.append(extra_of)
            chooser.ask = None                # no question in the middle of a rip
            choices[item.title.id] = chooser.choose(item.title, extra_of["original"])
        o = outputs[i - 1]
        title, dst = o["title"], o["dst"]
        if o["name"] and (o["name"], o["year"]) != shown:      # the next film: its name and poster
            shown = (o["name"], o["year"])
            ui.disc_identified(o["name"], o["year"], "movie", o["note"])
        waiting = [a.title for a in adds.waiting()]
        ui.rip_sizes(*_rip_sizes(sc, [x["title"] for x in outputs[i - 1:]] + waiting))
        ui.rip_started(f"{o['display']} (title {title.id})", i, len(outputs) + len(waiting))
        had = set(raw_dir.iterdir()) if raw_dir.is_dir() else set()
        try:
            raw, choice = _rip_and_verify(cfg, tools, sc, title, raw_dir, extra, ui, choices[title.id])
        except (makemkv.MakeMKVError, VerifyError, NoSpaceError) as exc:
            if isinstance(exc, NoSpaceError) and not o.get("added"):
                raise
            if not _took_skip(sc, f"{o['display']} (title {title.id})"):
                if not o.get("added"):
                    raise
                _added_failed(tools, sc, ui, f"title {title.id}", exc, raw_dir, had, result)
            continue
        result.ripped.append(raw)
        rawdir.keep(raw)                      # finished: kept if the rip stops later
        job = Job(src=str(raw), dst=str(dst), preset_file=str(preset_file), disc_key=_disc_key(sc),
                  original_language=o["original"], title_tag=o["title_tag"],
                  title_key=title_key(title), layout=tracks.file_layout(choice, title, cfg.languages),
                  preset_name=preset_name, expected_duration=title.duration,
                  delete_raw=cfg.behavior.delete_raw_after_encode, label=o.get("label") or dst.stem,
                  kind="extra" if o.get("added") else "movie",
                  flag=o["flag"], extra_languages=list(opts.extra_languages), **_track_fields(choice),
                  name_later=name_later if i == 1 and single else {}, disc_kind=sc.kind or "", xxx=o.get("xxx", ""), sure=o.get("sure", ""), **(split if i == 1 else {}))
        if queue is not None and opts.encode:
            result.jobs.append(queue.add(job))
    named_now = pick.source == "known" and bool(name) and not pick.name     # a known disc whose name was found now
    if pick.titles and (pick.source in ("ask", "thediscdb", "score", "override") or named_now
                        or any(f.name for f in films)):
        known_name = title_name if (name or opts.name) else ""      # a name made from the label isn't one: guess again next time
        remember(KnownDiscs(cfg.state_dir / "known_discs.json"), sc.content_hash, sc.label, pick, known_name, year)
    if pick.flagged:
        log.warning("FLAGGED disc '%s': %s. Ripped %d titles; check them and delete the wrong one(s).",
                    sc.label, pick.flagged, len(pick.titles))
    _flag_read_errors(sc, result)
    return result


# --------------------------------------------------------------------------- a subtitle picked by hand

def retag_subtitles_for_disc(mkvmerge, queue: EncodeQueue, job: Job, languages: dict[int, str]) -> int:
    """A subtitle tagged with the wrong language, corrected in the check window: the tag is fixed in
    every waiting rip from the same disc (same tracks) before it is encoded. Returns how many."""
    changed = 0
    for j in _same_disc_waiting(queue, job):
        if Path(j.src).is_file():
            subcheck.set_subtitle_languages(mkvmerge, Path(j.src), languages)
            changed += 1
    return changed


def _same_disc_waiting(queue: EncodeQueue, job: Job) -> list[Job]:
    return [j for j in list(queue.jobs)
            if (j is job or j.id == job.id or (job.disc_key and j.disc_key == job.disc_key and j.layout == job.layout))
            and j.status in (PENDING, HELD)]


def use_subtitles_for_disc(cfg: Config, queue: EncodeQueue, job: Job, picks: list[int]) -> int:
    """Subtitle tracks picked in the check window for a waiting encode: used for every waiting
    encode from the same disc (same tracks), and remembered for the show's later discs.
    Returns how many encodes were changed."""
    changed = 0
    for j in _same_disc_waiting(queue, job):
        queue.update(j, subtitle_tracks=list(picks))
        changed += 1
    if job.kind != "movie" and job.layout and cfg.series.remember_tracks:
        store = series.SessionStore(cfg.state_dir)
        session = store.active()
        if session is not None:
            session.track_choices[job.layout] = {"audio": job.audio_tracks, "subtitles": list(picks)}
            store.save(session)
            log.info("Remembered subtitle %s for later discs of %s", ", ".join(map(str, picks)), session.show)
    return changed


# --------------------------------------------------------------------------- series

def _disc_key(sc) -> str:
    return sc.content_hash or f"label:{sc.label}"


def title_key(title) -> str:
    return f"{title.source_file}|{title.duration}"


def ripped_before(queue: EncodeQueue | None, key: str) -> set[str]:
    """Titles of this disc already in the queue with something to show for it (encoded, or a raw
    file still waiting): ripping them again would only repeat work."""
    if queue is None:
        return set()
    return {j.title_key for j in queue.jobs if j.disc_key == key and j.title_key
            and (j.status == DONE or (j.status != FAILED and Path(j.src).exists()))}


def _series_session(cfg, ui, sc, store, session, same=False, follows=None):
    """Active session, or one started from TheDiscDB / by asking. Returns (session, provisional)."""
    db = sc.db
    db_states_season = bool(db) and any(t.season for t in db.titles if t.item_type.lower() == "episode")
    if session and db_states_season and db.media_type.lower() == "series" \
            and db.media_title.lower() == session.show.lower() and db.season != session.season:
        switch = ui.confirm(f"This disc is season {db.season} of {session.show} (the session is season "
                            f"{session.season}). Continue in a season {db.season} session?")
        if switch is not False:                    # yes, or nobody to ask: TheDiscDB knows best
            log.info("'%s' is season %d: switching the session to season %d", sc.label, db.season, db.season)
            return store.start(session.show, db.season, year=session.year or db.year), False
    if session and series.label_season(sc.label) == session.season \
            and any(series.same_show(v, session.show) for v in series.show_variants(sc.label)):
        log.info("'%s' is %s season %d: continuing the session (next episode %d)", sc.label, session.show,
                 session.season, session.next_episode)
        return _named_again(cfg, sc, store, session), False
    if session and same:                               # you said so when the disc went in (Start a series)
        return session, False
    if session:
        keep = ui.confirm(f"Continue the series session '{session.show}' season {session.season} "
                          f"(next episode {session.next_episode})? No = start a new session")
        if keep is not False:          # yes, or nobody to ask (watch mode)
            return session, False
        store.end()
        log.info("Ended the session '%s' season %d; starting a new one.", session.show, session.season)
    db = sc.db
    if db and db.media_type.lower() == "series":
        seasons = Counter(t.season for t in db.titles if t.item_type.lower() == "episode" and t.season)
        season = seasons.most_common(1)[0][0] if seasons else 1
        log.info("Starting series session from TheDiscDB: %s season %d", db.media_title, season)
        return store.start(db.media_title, season, year=db.year), False
    named_season = series.label_season(sc.label)
    coming = ""                                        # Start a series: the season after the one just finished
    if follows and (_unnamed(sc) or any(series.same_show(v, follows[0]) for v in series.show_variants(sc.label))):
        coming, named_season = follows[0], named_season if named_season is not None else follows[1] + 1
        if series.label_season(sc.label) is None:
            log.info("'%s' is taken for %s season %d, after season %d", sc.label, coming, named_season, follows[1])
    if not coming and named_season is not None and series.label_starts_season(sc.label) and series.show_from_label(sc.label):
        # 'ONE_PIECE_S1_P1_D1': show, season and first episode all come from the label
        show = series.known_show(sc.label, cfg.tmdb.api_key, cfg)
        log.info("Starting series session from the disc name: %s season %d, from episode 1 (change it in the "
                 "episode review)", show, named_season)
        return store.start(show, named_season, 1), False
    guessed = coming or series.known_show(sc.label, cfg.tmdb.api_key, cfg)
    if hasattr(ui, "ask_series"):                    # the window: all of it in one question
        found = _which_season(cfg, sc, guessed) if guessed and named_season is None else None
        begun = store.load(series.Session(guessed, named_season).file_name) if guessed and named_season else None
        answer = ui.ask_series(guessed, found[0] if found else named_season or 1,
                               found[1] if found else begun.next_episode if begun else 1,
                               f"The episode lengths fit season {found[0]}, says {found[2]}." if found else "")
        if answer:
            return store.start(answer[0], answer[1], answer[2]), False
        show = None
    else:
        show = ui.ask_text("Show name", guessed)
    label_season, start = named_season or 1, 1
    which = "Season number"
    if show and named_season is None:                # its name doesn't say: the lengths of its episodes may
        found = _which_season(cfg, sc, show)
        if found:
            label_season, start, whose = found
            which = f"Season number (the episode lengths fit season {label_season}, says {whose})"
            log.info("'%s' looks like season %d of %s, from episode %d on: its episodes are that long (%s)", sc.label,
                     label_season, show, start, whose)
    if show is None:  # nobody to ask
        s = store.start(series.known_show(sc.label, cfg.tmdb.api_key, cfg) or "Unknown Show", label_season)
        log.warning("No series session and nobody to ask: using '%s' season 1 — naming held for review", s.show)
        return s, True
    season_txt = ui.ask_text(which, str(label_season)) or str(label_season)
    try:
        season = int(season_txt)
    except ValueError:
        season = 1
    start = str(start if season == label_season else 1)
    first = ui.ask_text("First episode on this disc", start) or start
    return store.start(show, season, int(first) if first.isdigit() else 1), False


def _named_again(cfg, sc, store, session):
    """A session nothing was ripped into yet, whose show wasn't found when it began ('Tudors'), gets the name the
    show is found under now ('The Tudors')."""
    if session.discs or session.tmdb_id is not None:
        return session
    name = series.known_show(sc.label, cfg.tmdb.api_key, cfg)
    if not name or name == session.show or not series.same_show(name, session.show):
        return session
    log.info("The show %r is %r: its season %d goes on under that name", session.show, name, session.season)
    old = store.dir / session.file_name
    new = store.start(name, session.season)
    if not new.discs:
        new.next_episode = session.next_episode
        store.save(new)
    if new.file_name != old.name:
        old.unlink(missing_ok=True)
    return new


def _which_season(cfg, sc, show: str) -> tuple[int, int, str] | None:
    """The season and first episode this disc's episode lengths fit (series.guess_season)."""
    plans, _ = series.plan_episodes(sc.info, cfg.series, 1, 1, None)
    eps = [p for p in plans if p.include and p.kind == "episode"]
    if len(eps) < 2 or any(p.episode_last for p in eps):
        return None
    lengths = {}
    if cfg.thediscdb.enabled:
        try:
            lengths = identify.thediscdb_client(cfg).show_episode_lengths(show, None)
        except Exception as exc:  # noqa: BLE001 - only a suggestion
            log.info("TheDiscDB episode lengths: %s", exc)
    return series.guess_season(cfg.tmdb.api_key, show, [series.full_length(p.title) for p in eps], lengths)


def episode_parts(cfg: Config, sc) -> dict:
    """{title id: [playlist.TitlePart]} for titles that hold several episodes: Blu-ray playlists
    whose clips are the episodes, and titles TheDiscDB says hold several episodes (DVDs, or a
    Blu-ray whose playlist can't be read), which are cut at chapter marks after the rip."""
    parts = {}
    if sc.kind in (None, "bluray") and sc.mount is not None:
        if series.films_disc(sc.db):        # films back to back in one playlist: any length
            low, high = FEATURE_MIN, 6 * 3600
        else:
            low, high = cfg.series.min_episode_seconds, cfg.series.max_episode_seconds
        parts = playlist.splittable(sc.info, playlist.disc_clips(sc.mount, sc.info), low, high)
    if sc.db and sc.db.media_type.lower() == "series":
        for tid, dt in match_db_titles(sc.info, sc.db).items():
            count = dt.episode_count if dt.item_type.lower() == "episode" else 1
            title = sc.info.title(tid)
            if count >= 2 and tid not in parts and title.chapters >= count:
                log.info("%s holds episodes %d-%d (TheDiscDB); it is cut at chapter marks after the rip",
                         title.source_file or f"title {tid}", dt.episode, dt.episode_last)
                parts[tid] = playlist.chapter_parts(title, count)
    return parts


def play_all_parts(cfg: Config, sc, count: int) -> tuple[int, list] | None:
    """(title id, pieces) to cut the disc's play-all title into `count` episodes: the longest title
    long enough for them. On a Blu-ray whose playlist has exactly `count` clips, the clips are the
    episodes; otherwise equal pieces moved onto the chapter marks after the rip."""
    se = cfg.series
    fits = [t for t in sc.info.titles if count * se.min_episode_seconds <= t.duration <= count * se.max_episode_seconds]
    if not fits:
        return None
    title = max(fits, key=lambda t: (t.duration, -t.id))
    if sc.kind in (None, "bluray") and sc.mount is not None:
        clips = playlist.disc_clips(sc.mount, sc.info).get(title.id) or []
        if len(clips) == count:
            return title.id, playlist.make_parts(title, clips)
    if title.chapters < count and _by_theme(sc):
        parts = playlist.chapter_parts(title, count)
        for p in parts:
            p.by_theme = True
        return title.id, parts
    if title.chapters < count:
        log.warning("%s has only %d chapters: it can't be cut into %d episodes",
                    title.source_file or f"title {title.id}", title.chapters, count)
        return None
    return title.id, playlist.chapter_parts(title, count)


def _by_theme(sc) -> bool:
    """A DVD title without chapter marks for its episodes can be cut by the opening music (needs VLC).
    A Blu-ray says itself where its episodes are."""
    from discrip import theme
    return sc.kind == "dvd" and theme.available()


PLAY_ALL_FIT = 0.15      # the play-all may be off by 15% of one episode from a whole number of them
TMDB_FIT = 0.3           # ... by 30% when the episode length is TMDB's


def guess_play_all_count(cfg: Config, sc, plans: list, runtimes: list[int] = ()) -> int:
    """How many episodes the play-all title holds, when it clearly holds more than the separate
    episode titles found (a DVD with a 7-episode play-all and just one lone episode title); else 0.

    The episode length is taken from the episode titles found, or when there are none (Murder
    Drones: one 2:52 title of 8 chapters) from TMDB's episode lengths (`runtimes`, minutes); the
    longest title must be a whole number of those long and have a chapter mark for each."""
    se = cfg.series
    found = [p for p in plans if p.include and p.kind == "episode"]
    lengths = sorted(p.title.duration for p in found if se.min_episode_seconds <= p.title.duration <= se.max_episode_seconds)
    from_tmdb = not lengths
    if from_tmdb:
        lengths = sorted(m * 60 for m in runtimes if m)
        if not lengths:
            return 0
    each = lengths[len(lengths) // 2]
    longest = max(sc.info.titles, key=lambda t: (t.duration, -t.id))
    count = round(longest.duration / each)
    have = len(series.covered(found))
    # TMDB's lengths are whole minutes (with or without credits): more slack, but then a chapter
    # mark per episode and no more
    if count <= max(1, have) or abs(longest.duration - count * each) > (TMDB_FIT if from_tmdb else PLAY_ALL_FIT) * each:
        return 0
    if longest.chapters < count:
        if count > series.MAX_SPLIT or not _by_theme(sc):
            return 0
    elif from_tmdb and longest.chapters != count:
        return 0
    log.info("Title %d (%s) is about %d episodes long (%s each) but only %d separate episode title(s) were "
             "found: it is cut into %d", longest.id, fmt_duration(longest.duration), count, fmt_duration(each),
             have, count)
    return count


def _split_into(cfg, sc, plans: list, count: int, season: int, first: int,
                why: str = "you said") -> tuple[list, dict] | None:
    """The plans with the play-all title cut into `count` episodes, everything else left out."""
    found = play_all_parts(cfg, sc, count)
    if found is None:
        return None
    tid, pieces = found
    parts = {tid: pieces}
    new, _ = series.plan_episodes(sc.info, cfg.series, season, first, None, parts=parts)
    for p in new:
        mine = isinstance(p.title, playlist.TitlePart) and p.title.parent_id == tid
        if p.kind == "episode" and not mine and p.include:
            p.include, p.note = False, f"not ripped: title {tid} is cut into {count} episodes instead"
        if mine:
            p.include, p.kind = True, "episode"
    series.renumber(new, first)
    t = sc.info.title(tid)
    log.info("This disc has %d episodes (%s): title %d (%s) is cut into %d", count, why, tid,
             ", ".join(x for x in (t.source_file, fmt_duration(t.duration)) if x), count)
    return new, parts


def _find_piece(parts: dict, source_file: str):
    return next((x for pieces in parts.values() for x in pieces
                 if x.source_file.lower() == (source_file or "").lower()), None)


def _plan_entry(plan) -> dict:
    """A title's plan as kept with the disc (known discs, titles skipped for now)."""
    return {"source_file": plan.title.source_file, "duration": plan.title.duration, "season": plan.season,
            "episode": plan.episode, "episode_last": plan.episode_last, "episode_title": plan.episode_title,
            "kind": plan.kind, "whole_show": plan.whole_show}


def _skipped_plans(sc, entries, parts: dict | None = None) -> list | None:
    """The titles you skipped for now on this disc last time, with the numbers they had then
    (None when there are none, or the disc doesn't have them)."""
    plans = []
    for e in entries or []:
        t = find_by_source(sc.info, e["source_file"], e.get("duration")) or _find_piece(parts or {}, e["source_file"])
        if t is None:
            log.warning("'%s': the title skipped last time (%s) isn't on the disc now; it is planned as usual",
                        sc.label, e["source_file"])
            return None
        plans.append(series.EpisodePlan(t, True, e["season"], e.get("episode"), e.get("episode_title", ""),
                                        e.get("kind", "episode"), "skipped for now last time",
                                        "user" if e.get("episode_title") else "", episode_last=e.get("episode_last"),
                                        whole_show=bool(e.get("whole_show"))))
    return plans or None


def _known_episode_plans(cfg, sc, parts: dict | None = None) -> list | None:
    entry = KnownDiscs(cfg.state_dir / "known_discs.json").get(sc.content_hash, sc.label)
    if not entry or "episodes" not in entry:
        return None
    plans = []
    for e in entry["episodes"]:
        t = find_by_source(sc.info, e["source_file"], e.get("duration")) or _find_piece(parts or {}, e["source_file"])
        if t is None:
            return None
        title = e.get("episode_title", "")
        # a bonus clip's name an older DiscRip gave an episode isn't kept: the season's list names it
        wrong = e.get("kind", "episode") == "episode" and series.looks_extra(title)
        plans.append(series.EpisodePlan(t, True, e["season"], e.get("episode"), title,
                                        e.get("kind", "episode"), "known disc",
                                        "known" if wrong else "user" if title else "",
                                        episode_last=e.get("episode_last"), whole_show=bool(e.get("whole_show"))))
    series.specials_as_extras(plans, cfg.series, entry.get("season") or 0)      # remembered by an older DiscRip
    return plans


def _on_the_way(queue, session) -> set[int]:
    """Episodes of the session's season ripped and waiting in the queue (not in the library yet)."""
    out: set[int] = set()
    for j in (queue.jobs if queue is not None else []):
        if j.kind != "episode" or j.status in (DONE, FAILED) or not (j.label or "").startswith(session.show):
            continue
        code = series.file_episodes(j.label)
        if code and code[0] == session.season:
            out.update(code[1])
    return out


def forget_disc(cfg: Config, queue: EncodeQueue | None, disc_key: str) -> list[str]:
    """Forget this disc: what DiscRip remembers of it (known_discs.json: its titles and names; the
    series session: its episodes; the queue: which titles were ripped, for resuming) is dropped, so
    the next time it goes in it is planned afresh, as a new disc (a series disc numbered from where
    it started before). The files already made stay. Returns what was forgotten, for the user."""
    from discrip.series import SessionStore
    done = []
    before = {"key": disc_key, "label": "", "known": None, "sessions": [], "jobs": []}      # for undo_forget
    path = cfg.state_dir / "known_discs.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if disc_key in data:
        before["known"] = data.pop(disc_key)
        label = before["label"] = before["known"].get("label") or disc_key
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        done.append(f"which titles of '{label}' were ripped and how they were named")
    store = SessionStore(cfg.state_dir)
    for session in store.all():
        if session.has_disc(disc_key):
            before["sessions"].append([session.file_name, session.discs[disc_key]])
            before["label"] = before["label"] or session.discs[disc_key].get("label", "")
            first = session.forget_disc(disc_key)
            store.save(session)
            done.append(f"its place in {session.show} season {session.season}"
                        + (f" (next time it is numbered from E{first:02d} again)" if first else ""))
    if identify.forget_scan(cfg, disc_key):
        done.append("its scan, so MakeMKV scans it afresh")
    if queue is not None:
        jobs = [j for j in queue.jobs if j.disc_key == disc_key]
        before["jobs"] = [[j.id, j.title_key] for j in jobs]
        for j in jobs:
            queue.update(j, disc_key="", title_key="")
        if jobs:
            done.append(f"which of its titles are in the queue ({len(jobs)}), so nothing is skipped as already ripped")
    log.info("Forgot disc %s: %s", disc_key, "; ".join(done) or "nothing was remembered of it")
    if before["known"] or before["sessions"] or before["jobs"]:
        try:
            (cfg.state_dir / FORGOTTEN).write_text(json.dumps(before, indent=1, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            log.warning("Forget this disc can't be undone: %s", exc)
    return done


FORGOTTEN = "forgotten_disc.json"


def forgotten_disc(cfg: Config) -> dict | None:
    """The disc forgotten last, with all that was remembered of it; None when there is none."""
    try:
        data = json.loads((cfg.state_dir / FORGOTTEN).read_text(encoding="utf-8"))
        return data if data.get("key") else None
    except (OSError, ValueError, AttributeError):
        return None


def undo_forget(cfg: Config, queue: EncodeQueue | None) -> str:
    """Undo the last Forget this disc. What was learned of the disc since then stays. Returns its label ("" =
    nothing to undo)."""
    from discrip.series import SessionStore
    was = forgotten_disc(cfg)
    if was is None:
        return ""
    key = was["key"]
    if was.get("known"):
        path = cfg.state_dir / "known_discs.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if key not in data:
            data[key] = was["known"]
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
    store = SessionStore(cfg.state_dir)
    for file_name, disc in was.get("sessions") or []:
        session = store.load(file_name)
        if session is not None and not session.has_disc(key):
            session.discs[key] = disc
            store.save(session)
    for job_id, title_key in was.get("jobs") or []:
        job = queue.get(job_id) if queue is not None else None
        if job is not None and not job.disc_key:
            queue.update(job, disc_key=key, title_key=title_key)
    (cfg.state_dir / FORGOTTEN).unlink(missing_ok=True)
    log.info("Forget this disc undone: %s", was.get("label") or key)
    return was.get("label") or key


def _rip_again(ui, sc, episodes, result) -> bool:
    """A disc ripped before in this session: rip it all again? (No = skipped.)"""
    again = ui.confirm(f"'{sc.label}' was already ripped in this session "
                       f"({', '.join(f'E{e:02d}' for e in episodes) or 'no episodes'}). Rip it again?", default=False)
    if not again:
        result.skipped = "already ripped in this session"
        log.warning("Skipping '%s': %s. (To plan it afresh, e.g. to tick a title left out last time: right-click "
                    "one of its files in the queue -> Forget this disc, then put it in again.)", sc.label, result.skipped)
    return bool(again)


def wrong_box_disc(sc, session) -> str:
    """The show's box goes in disc by disc: why this one looks like the wrong disc ("" = it fits, or nobody
    can tell). Numbers from TheDiscDB are compared with each other, else the ones in the discs' names."""
    from discrip.filmlength import label_disc
    discs = [d for d in session.discs.values() if not d.get("forgotten")]
    n = sc.db.disc_index if sc.db and sc.db.disc_count >= 2 else 0
    done = {d["disc"] for d in discs if d.get("disc")} if n else set()
    if not done:
        n = label_disc(sc.label) or 0
        done = {x for x in (label_disc(d.get("label", "")) for d in discs) if x}
    if not n or not done:
        return ""
    who = f"{session.show} season {session.season}"
    if n in done:
        return f"This looks like disc {n} of {who}, and another disc {n} was ripped already"
    missing = [i for i in range(max(done) + 1, n)]
    if not missing:
        return ""                                   # the next one, or one that was left out before
    which = f"disc {missing[0]} hasn't" if len(missing) == 1 else f"discs {missing[0]} to {missing[-1]} haven't"
    return f"This is disc {n} of {who}, but {which} been ripped yet"


def _fill_gaps(ui, sc, session, plans, gaps, had_eps, result) -> bool:
    """A disc ripped before goes in again while episodes are missing from your library: offer to rip
    only those (the rest is unticked, so the review shows it). False = don't rip the disc."""
    hits = [p for p in plans if p.include and p.kind == "episode" and set(p.numbers) & gaps]
    if not hits:
        log.info("'%s' doesn't hold the missing episode%s", sc.label, "" if len(gaps) == 1 else "s")
        return _rip_again(ui, sc, had_eps, result)
    names = ", ".join(series.episode_label(session, n) for p in hits for n in p.numbers)
    only = ui.confirm(f"{session.show} season {session.season}: {names} {'is' if len(hits) == 1 else 'are'} "
                      f"missing from your library and on '{sc.label}'. Rip only "
                      f"{'that' if len(hits) == 1 else 'those'}?", default=True)
    if only is False:
        return _rip_again(ui, sc, had_eps, result)
    for p in plans:
        if p.include and not any(p is h for h in hits):
            p.include, p.note = False, "in your library"
    log.info("'%s': ripping only what's missing from your library: %s", sc.label, names)
    return True


def _in_jellyfin(cfg, ui, sc, session, plans, result) -> list:
    """The disc's episodes that Jellyfin has already: asked once. Returns those that aren't ripped (unticked); all of
    them, with result.skipped set, when the disc isn't ripped."""
    from discrip import serverfilms
    there = serverfilms.episodes(cfg, session.show, session.year, session.tmdb_id)
    good = serverfilms.worth_keeping(there, sc.kind)
    todo = [p for p in plans if p.include and p.kind == "episode" and p.numbers]
    mine = [p for p in todo if all((p.season, n) in good for n in p.numbers)]
    if not mine:
        return []
    whole = len(mine) == len([p for p in plans if p.include])
    question = serverfilms.episodes_question(session.show, {(p.season, n) for p in mine for n in p.numbers}, there,
                                             whole, sc.kind)
    said = ui.confirm(question, default=not whole)
    if said is None or said is whole:                # nobody to ask, "again", or not only the others
        return []
    if whole:
        result.skipped = "you already have these episodes in Jellyfin"
        log.info("'%s' not ripped: %s", sc.label, result.skipped)
        return mine
    for p in mine:
        p.include, p.note = False, "you have it in Jellyfin"
    log.info("'%s': %s not ripped, you have them in Jellyfin", sc.label, ", ".join(p.code for p in mine))
    return mine


def _rip_series(cfg, tools, queue, opts, ui, sc, extra, store, session, db_client=None) -> RipResult:
    session, provisional = _series_session(cfg, ui, sc, store, session, opts.same_series, opts.follows)
    if opts.language_answer is not None:            # the rest of the show's discs aren't asked again
        session.language_answer = list(opts.language_answer)
        store.save(session)
    from discrip import discid
    made = discid.disc_year(sc.mount)
    if made and (session.made is None or made < session.made):
        session.made = made                 # nothing of the show is newer than its discs
    settle_show(cfg, session)               # name and year, before the poster is shown
    if cfg.tmdb.api_key and session.tmdb_id:
        threading.Thread(target=seasonhelp.fetch_show, args=(cfg, replace(session)), name="all-seasons",
                         daemon=True).start()
    key = _disc_key(sc)
    from discrip import serverfilms
    going_on = opts.resume if opts.resume and opts.resume.get("plans") else None     # the disc came out and is back
    if going_on and going_on["key"] != key:
        raise makemkv.MakeMKVError(f"'{sc.label}' isn't the disc that came out ('{going_on['label']}'): nothing more "
                                   "was ripped. Press Rip to rip this one")
    result = going_on["result"] if going_on else RipResult(sc.label, "series")
    parts = going_on["parts"] if going_on else episode_parts(cfg, sc)
    again_plans = _skipped_plans(sc, session.discs.get(key, {}).get("skipped"), parts)
    if again_plans:                         # Skip for now, last time: only those titles, same numbers
        log.info("'%s': ripping what you skipped for now last time: %s", sc.label,
                 ", ".join(p.code if p.kind == "episode" else (p.episode_title or f"title {p.title.id}")
                           for p in again_plans))
    if serverfilms.source(cfg) and not going_on:
        ui.rip_step("Looking at the shows on your server")
    elsewhere = {n for s, n in serverfilms.worth_keeping(     # a season you have moved to your server isn't missing
        serverfilms.episodes(cfg, session.show, session.year, session.tmdb_id), sc.kind) if s == session.season}
    seen_before = session.has_disc(key)
    had_eps: list[int] = []
    gaps: set[int] = set()                  # episodes missing from your library: this disc may hold them
    if not again_plans and session.has_disc(key):
        had_eps = session.discs[key].get("episodes", [])
        gaps = set(series.missing_episodes(cfg, session, _on_the_way(queue, session) | elsewhere))
        if gaps:
            log.info("'%s' was ripped before; %s season %d is missing %s in your library: looking for %s "
                     "on this disc", sc.label, session.show, session.season,
                     ", ".join(series.episode_label(session, n) for n in sorted(gaps)),
                     "it" if len(gaps) == 1 else "them")
        elif not _rip_again(ui, sc, had_eps, result):
            return result
    odd_disc = "" if again_plans or session.has_disc(key) else wrong_box_disc(sc, session)
    if odd_disc:
        numbers = "" if sc.db else " Its episode numbers would go on from the last disc you ripped."
        if ui.confirm(f"{odd_disc}.{numbers} Rip this disc anyway?", default=True) is False:
            result.skipped = "not the disc you wanted from the box"
            log.info("'%s' not ripped: %s", sc.label, odd_disc)
            return result
        log.warning("'%s': %s", sc.label, odd_disc)
        result.warning = odd_disc

    from discrip import sure as how
    how_sure = how.show(session, sc.label, db=bool(sc.db), provisional=provisional)
    ui.disc_details({"found": "TheDiscDB" if sc.db else "TMDB" if session.tmdb_id else "the disc's name",
                     "sure": how_sure.word, "sure_why": how_sure.why,
                     "language": tracks.lang_name(session.original_language) if session.original_language else "",
                     "language_code": session.original_language or ""})
    ui.disc_identified(session.show, session.year, "tv",
                       f"disc {sc.db.disc_index} of {sc.db.disc_count}" if sc.db and sc.db.disc_count else "")
    ui.disc_details({"season": discinfo.season_list(session)})      # the info card; its episodes are marked below
    waiting = series.skipped_before(cfg, store.all(), session, key, _on_the_way(queue, session))
    if waiting:                             # Skip for now on an earlier disc: so it isn't forgotten
        log.warning("%s: you skipped %s for now. Put %s in again to rip %s", session.show,
                    series.skipped_text(waiting), "that disc" if len({d for _, d in waiting}) == 1 else "those discs",
                    "it" if len(waiting) == 1 else "them")
        ui.disc_details({"skipped": series.skipped_text(waiting)})
    known = None if again_plans or going_on else _known_episode_plans(cfg, sc, parts)
    if going_on:
        plans, source = going_on["plans"], "known"       # as you accepted them
    elif again_plans:
        plans, source = again_plans, "known"
    elif known:
        plans, source = known, "known"
    else:
        # TheDiscDB knows which disc of the set this is: number from there, not from the session
        # (right even when disc 3 is ripped before disc 2)
        disc_no = series.label_disc(sc.label)
        first = identify.first_episode_from_db(cfg, sc, db_client) or (min(had_eps) if gaps and had_eps else
                                                                          session.forgotten_first(key))
        if not first and not sc.db and not opts.in_turn:       # disc 3 before disc 2: as on its other seasons
            first = seasonhelp.learned_first(store.all(), session, disc_no, key)
            length = len(series.season_runtimes(session, cfg.tmdb.api_key)) if first else 0
            if first and length and first > length:
                first = None
            if first and first != session.next_episode:
                log.info("'%s' is disc %d, put in out of turn: numbered from episode %d, from how many episodes the "
                         "discs of %s's other seasons hold", sc.label, disc_no, first, session.show)
        first = first or session.next_episode
        plans, source = series.plan_episodes(sc.info, cfg.series, session.season, first, sc.db, parts=parts)
        have = len(series.covered([p for p in plans if p.include and p.kind == "episode"]))
        if opts.episodes and have != opts.episodes:
            split = _split_into(cfg, sc, plans, opts.episodes, session.season, first)
            if split is None:
                log.warning("You said this disc has %d episodes, but no title is long enough to hold them "
                            "(found %d): ripping what was found", opts.episodes, have)
            else:
                (plans, parts), source = split, "you"
        elif opts.episodes:
            log.info("This disc has %d episodes (you said), and %d separate titles were found: nothing to cut",
                     opts.episodes, have)
        elif source == "heuristic" and not parts:
            runtimes = series.season_runtimes(session, cfg.tmdb.api_key)
            count, why = guess_play_all_count(cfg, sc, plans, runtimes), "guessed from the play-all length"
            if not count and have <= 1 and sc.kind == "dvd":        # a Blu-ray says itself how many it has
                count, why = _count_as_before(cfg, sc, session, store, disc_no, runtimes), \
                    "as disc %d of its other seasons" % (disc_no or 0)
            split = _split_into(cfg, sc, plans, count, session.season, first, why) if count > have else None
            if split is not None:
                plans, parts = split
    lengths, sure = {}, False               # sure: its episodes were found by their exact lengths
    if source == "heuristic" and not sc.db and not opts.titles and cfg.thediscdb.enabled:
        # the disc isn't on TheDiscDB, but the show may be (another region, another box): number the
        # episodes by their lengths in its episode list
        try:
            client = db_client or identify.thediscdb_client(cfg)
            lengths = client.show_episode_lengths(session.show, session.year)
        except Exception as exc:  # noqa: BLE001 - optional, never stops a rip
            log.info("TheDiscDB episode lengths: %s", exc)
            lengths = {}
        start = series.first_by_lengths(plans, lengths, session.season) if lengths else None
        if start is not None:
            if start != series.first_number(plans, first):
                log.info("'%s': its episodes are as long as %s S%02dE%02d on, on TheDiscDB (not E%02d): "
                         "numbered from there", sc.label, session.show, session.season, start,
                         series.first_number(plans, first))
            series.renumber(plans, start)
            first, sure = start, True
            for p in plans:
                if p.include and p.kind == "episode":
                    p.note = "; ".join(x for x in (p.note, "numbers: episode lengths on TheDiscDB") if x)
    series.fill_titles(session, cfg)                 # IMDb's or TMDB's episode titles
    if cfg.tmdb.api_key:
        if not session.original_language:
            session.original_language, session.original_title = series.tmdb_original(
                cfg.tmdb.api_key, "tv", session.show, session.year, session.tmdb_id)
    if source == "heuristic" and not opts.titles:
        # a title of no episode's length (nor two together) is an extra, not an episode
        runtimes = series.season_runtimes(session, cfg.tmdb.api_key)
        if series.fit_to_discs(session, plans, lengths):       # the discs say how many episodes there are
            runtimes = session.episode_runtimes
        if lengths and not sure and not opts.episodes:
            found = series.match_among_extras(plans, lengths, session.season, series.first_number(plans, first),
                                              series.season_length(session), cfg.series.rip_extras)
            if found:
                sure = True
                log.info("'%s': %s found among the disc's other titles by their exact lengths on TheDiscDB", sc.label,
                         ", ".join(p.code for p in found))
        if not opts.episodes:
            seasonhelp.next_season_starts(plans, session, runtimes,
                                          lambda: seasonhelp.following_session(cfg, store, session))
        # numbers the episodes too
        mine = [p for p in plans if not _of_next_season(session, p)]
        changed = [] if sure else series.drop_non_episodes(mine, runtimes, cfg.series.rip_extras)
        if opts.episodes and series.keep_count(plans, opts.episodes, changed):      # your count wins
            series.renumber(plans, series.first_number(plans, first))
        if _known_films(cfg, session.show, plans, runtimes, session.tmdb_id):    # a film of the show that fits: that film
            series.renumber(plans, series.first_number(plans, first))
    series.apply_known_titles(plans, session)
    seasonhelp.name_creditless(plans, session.original_language)
    if opts.titles:  # --title: rip exactly these, in this order
        by_id = {p.title.id: p for p in plans}
        for p in plans:
            p.include = False
        for tid in opts.titles:
            if tid in by_id:
                by_id[tid].include, by_id[tid].kind = True, "episode"
        series.renumber(plans, series.first_number(plans, session.next_episode))
    # the safety net: nothing of an episode's length is left out without you being told
    odd = series.left_out_episodes(plans, series.season_runtimes(session, cfg.tmdb.api_key))
    if odd:
        log.warning("'%s': %s left out but as long as an episode of %s (TMDB): check %s in the review",
                    sc.label, ", ".join(f"title {p.title.id} ({fmt_duration(p.title.duration)})" for p in odd),
                    session.show, "it" if len(odd) == 1 else "them")
    if opts.film_only:
        for p in plans:
            if p.include and p.kind == "extra":
                p.include, p.note = False, "skipped: no extras from this disc"
    if gaps and not _fill_gaps(ui, sc, session, plans, gaps, had_eps, result):
        return result

    done = ripped_before(queue, key)
    resumed = [p for p in plans if p.include and title_key(p.title) in done]
    if resumed and len(resumed) < len([p for p in plans if p.include]):
        for p in resumed:
            p.include, p.note = False, "already ripped (resuming)"
        log.info("Resuming '%s': %s already ripped, ripping the rest", sc.label,
                 ", ".join(p.code for p in resumed))
    note_film_names(cfg, session.show, plans, session.tmdb_id)   # so the review says which film names were found
    ui.disc_details({"season": discinfo.season_list(session), "episode_plans": plans})
    accepted = going_on["accepted"] if going_on else \
        ui.review_episodes(plans, session.show, cfg.series.naming, session.next_episode, session)
    source = going_on["source"] if going_on else source
    if accepted is False:
        result.skipped = "cancelled in review"
        log.info("Cancelled.")
        return result
    hold = accepted is None and (source == "heuristic" or provisional)
    problems = series.validate_plan(plans)
    if problems and not hold:
        raise series_error(problems)
    begun = any(not p.include for p in resumed)         # the rest of a disc that was stopped halfway
    if not (hold or going_on or again_plans or seen_before or begun):
        in_jellyfin = _in_jellyfin(cfg, ui, sc, session, plans, result)
        if result.skipped:                   # its numbers are remembered, and the next disc goes on after them
            KnownDiscs(cfg.state_dir / "known_discs.json").put(sc.content_hash, sc.label, {
                "name": session.show, "season": session.season,
                "episodes": [_plan_entry(p) for p in plans if p.include]})
            numbers = series.covered([p for p in in_jellyfin if not _of_next_season(session, p)])
            session.next_episode = max([session.next_episode, *(n + 1 for n in numbers)])
            store.save(session)
            return result
        resumed = [p for p in resumed if not any(p is q for q in in_jellyfin)] + in_jellyfin    # on this disc, but not ripped now
    if hold:
        log.warning("Episode numbers for '%s' are a guess (%s); ripping everything, final names wait for "
                    "'discrip series review'.", sc.label, "no TheDiscDB match" if source == "heuristic" else source)

    store.save(session)
    raw_dir = _raw_dir(cfg, sc.label)
    preset_file, preset_name = cfg.handbrake.series_preset(sc.kind)
    ext = handbrake.output_ext_for(cfg.handbrake.output_ext, preset_file, preset_name)
    log.info("HandBrake preset for this %s series: %r (.%s)", {"dvd": "DVD", "bluray": "Blu-ray"}.get(sc.kind, "disc"),
             preset_name, ext)
    adds = opts.add_titles or AddTitles()
    adds.begin()
    todo = sorted((p for p in plans if p.include and not adds.holds(p)),
                  key=lambda p: p.kind == "extra")      # extras last: stop early
    todo = _scratched_last(sc, todo, lambda p: p.title)
    # this season's choices first, then the show's other seasons (same box set, same tracks)
    memory = ChainMap(session.track_choices, *[o.track_choices for o in store.all()
                                                 if o.show == session.show and o.season != session.season]) \
        if cfg.series.remember_tracks else None
    chooser = tracks.TrackChooser(cfg.languages, ui.ask_tracks, memory, subtitles=opts.subtitle_pick)
    choices = {p.title.id: chooser.choose(p.title, session.original_language) for p in todo}   # same layout on every episode: asks once
    pending_entry = going_on["entry"] if going_on else {"disc_key": key, "label": sc.label, "plans": []}
    if opts.resume is not None:             # when the disc comes out: go on from here
        opts.resume.update(key=key, label=sc.label, plans=plans, parts=parts, result=result, accepted=accepted,
                           source=source, entry=pending_entry)
    def staging_for(s):
        return series.staging_dir(cfg, s.show, s.season, s.year, s.tmdb_id, s.imdb_id) / safe_name(sc.label or key)
    staging = staging_for(session)
    disc_note = f"disc {sc.db.disc_index} of {sc.db.disc_count}" if sc.db and sc.db.disc_count else ""
    if tools.mkvmerge is None and any(isinstance(p.title, playlist.TitlePart) for p in todo):
        # say so now, not after a 40-minute rip
        raise playlist.SplitError("This disc has its episodes in one long title; cutting them apart needs mkvmerge "
                                  "(install MKVToolNix).")
    cut: dict[int, dict[int, Path]] = {}            # parent title id -> {piece id: file}
    skipped_whole: set[int] = set()                 # titles you skipped that hold several episodes
    skipped_plans: list = []                        # Skip for now: ripped when the disc goes in again
    failed: list = []                               # added by you, and couldn't be ripped
    films = _name_films(cfg, ui, sc, session, [p for p in todo if p.kind == "film"])
    rip_disc_at_once(cfg, tools, sc, [p.title for p in todo], raw_dir, extra, ui,
                     added=lambda: [a.title for a in adds.waiting()])
    i = 0
    while True:
        i += 1
        if i <= len(todo):
            plan = todo[i - 1]
            if isinstance(plan.title, playlist.TitlePart) and plan.title.parent_id not in cut:
                todo += _added_plans(adds.take_pieces(plan.title.parent_id), session, done)
        else:                                       # the disc's own titles are done: what you added
            item = adds.take()
            if item is None:
                break
            more = _added_plans([item, *adds.take_pieces(getattr(item.title, "parent_id", -1))], session, done)
            if not more:
                i -= 1
                continue
            todo += more
            plan = more[0]
            if isinstance(plan.title, playlist.TitlePart):  # its whole title is gone: ripped and cut again
                cut = {}
                skipped_whole.discard(plan.title.parent_id)
        if plan.title.id not in choices:
            chooser.ask = None                      # no question in the middle of a rip
            choices[plan.title.id] = chooser.choose(plan.title, session.original_language)
        if getattr(plan, "merged", False):          # its episode is in the file before it (_keep_whole)
            continue
        film = films.get(plan.title.id)
        waiting = [a.title for a in adds.waiting()]
        ui.rip_sizes(*_rip_sizes(sc, [p.title for p in todo[i - 1:]] + waiting))
        if film:
            dst = film["dst"]
            if film["name"]:
                ui.disc_identified(film["name"], film["year"], "movie", film["note"])
            ui.rip_started(film["display"], i, len(todo) + len(waiting))
        else:
            final = series.episode_path(cfg, session.show, plan, ext, session.year, session.tmdb_id,
                                        session.imdb_id)
            dst = staging / final.name if hold else final
            ui.rip_started(f"{session.show} {plan.code}", i, len(todo) + len(waiting))
        what = film["display"] if film else f"{session.show} {plan.code} (title {plan.title.id})"
        piece = isinstance(plan.title, playlist.TitlePart)
        if piece and plan.title.parent_id in skipped_whole:      # its whole title was skipped
            log.warning("Skipped %s too: it is in the title you skipped", what)
            sc.stats.setdefault("skipped", []).append(what)
            skipped_plans.append(plan)
            continue
        had = set(raw_dir.iterdir()) if raw_dir.is_dir() else set()
        try:
            if piece:
                together = todo[i - 1:] if plan.added else todo      # the ones before it are cut already
                raw, choice = _rip_piece(cfg, tools, sc, plan.title, together, raw_dir, extra, ui,
                                         choices[plan.title.id], cut, parts)
                if getattr(plan, "whole", False):        # all the episodes in one file after all
                    plan.whole = False
                    series.apply_known_titles([plan], session)
                    final = series.episode_path(cfg, session.show, plan, ext, session.year, session.tmdb_id,
                                                session.imdb_id)
                    dst = staging / final.name if hold else final
                    text = f"{plan.code} is one file: it isn't clear where its episodes start"
                    result.flagged = f"{result.flagged}; {text}" if result.flagged else text
            else:
                raw, choice = _rip_and_verify(cfg, tools, sc, plan.title, raw_dir, extra, ui,
                                              choices[plan.title.id])
        except (makemkv.MakeMKVError, VerifyError, NoSpaceError, playlist.SplitError) as exc:
            if isinstance(exc, (NoSpaceError, playlist.SplitError)) and not plan.added:
                raise
            if not _took_skip(sc, what):
                if not plan.added:
                    raise
                _added_failed(tools, sc, ui, what, exc, raw_dir, had, result)
                failed.append(plan)
                continue
            if piece:
                skipped_whole.add(plan.title.parent_id)
            skipped_plans.append(plan)
            continue
        if memory is not None and choice and choice.decided in ("lines", "timing", "ask") and choice.signature:
            memory[choice.signature] = tracks.remembered(choice)
        result.ripped.append(raw)
        rawdir.keep(raw)                      # finished: kept if the rip stops later
        picked = opts.show_choice.take() if opts.show_choice else None
        if picked:                            # Wrong show, picked while this title ripped
            session, msgs = switch_show(cfg, queue, store, session, picked, plans, tools)
            for m in msgs:
                log.info("  %s", m)
            by_id = {p.title.id: p for p in plans}
            for e in pending_entry["plans"]:
                if e["title_id"] in by_id and e.get("kind") != "film":
                    e["episode_title"] = by_id[e["title_id"]].episode_title
            staging = staging_for(session)
            ui.disc_identified(session.show, session.year, "tv", disc_note)
            ui.disc_details({"season": discinfo.season_list(session), "episode_plans": plans})
            if not film:
                final = series.episode_path(cfg, session.show, plan, ext, session.year, session.tmdb_id,
                                            session.imdb_id)
                dst = staging / final.name if hold else final
        if film:
            job = Job(src=str(raw), dst=str(dst), preset_file=str(film["preset_file"]),
                      preset_name=film["preset_name"], disc_key=key, title_key=title_key(plan.title),
                      original_language=film["original"], title_tag=film["title_tag"],
                      layout=tracks.file_layout(choice, plan.title, cfg.languages), expected_duration=plan.title.duration,
                      delete_raw=cfg.behavior.delete_raw_after_encode, label=dst.stem, kind="movie",
                      flag=film["flag"], extra_languages=list(opts.extra_languages), **_track_fields(choice))
            if film["flag"]:
                result.flagged = f"{result.flagged}; {film['flag']}" if result.flagged else film["flag"]
            if queue is not None and opts.encode:
                queue.add(job)
                result.jobs.append(job)
            if not hold and plan.episode_title:      # remembered with the disc: its name next time
                pending_entry["plans"].append({"title_id": plan.title.id, "source_file": plan.title.source_file,
                                               "duration": plan.title.duration, "season": plan.season,
                                               "episode": None, "episode_last": None,
                                               "episode_title": plan.episode_title, "kind": "film",
                                               "job_id": job.id, "raw": str(raw)})
            continue
        job = Job(src=str(raw), dst=str(dst), preset_file=str(preset_file), preset_name=preset_name,
                  disc_key=key, title_key=title_key(plan.title), original_language=session.original_language,
                  title_tag=_episode_title_tag(session, plan), layout=tracks.file_layout(choice, plan.title, cfg.languages),
                  expected_duration=plan.title.duration, delete_raw=cfg.behavior.delete_raw_after_encode,
                  label=f"{session.show} {plan.code}" + (f" {plan.episode_title}" if plan.episode_title else ""),
                  kind=plan.kind, review=key if hold else "", extra_languages=list(opts.extra_languages),
                  flag=dvdifo.flag(plan.title), **_track_fields(choice))
        if queue is not None and opts.encode:
            queue.add(job)
            result.jobs.append(job)
        pending_entry["plans"].append({"title_id": plan.title.id, "source_file": plan.title.source_file,
                                       "duration": plan.title.duration, "season": plan.season,
                                       "episode": plan.episode, "episode_last": plan.episode_last,
                                       "episode_title": plan.episode_title,
                                       "kind": plan.kind, "whole_show": plan.whole_show, "job_id": job.id, "raw": str(raw)})

    _forget_at_once(sc)
    todo = [p for p in todo if not any(p is q for q in failed)]
    ripped = [p for p in todo if not any(p is q for q in skipped_plans)]
    before = session.discs.get(key, {}).get("episodes", []) if again_plans or gaps else []
    earlier = {n for p in resumed if p.kind == "episode" and not _of_next_season(session, p) for n in p.numbers}
    mine = [p for p in todo if not _of_next_season(session, p)]
    session.record_disc(key, sc.label, sorted(set(before) | earlier | set(series.covered(
        [p for p in mine if any(p is q for q in ripped)]))), sc.db.disc_index if sc.db else 0)
    if series.covered(mine) and not gaps:           # the next disc starts after the skipped ones too
        session.next_episode = max(session.next_episode, max([*series.covered(mine), *earlier]) + 1)
    result.warning = _lacking_languages(cfg, queue, session, key, sc, [p for p in mine if p in ripped], result) \
        or result.warning
    following = _record_next_season(store, session, key, sc.label, ripped + resumed)
    if skipped_plans:
        session.discs[key]["skipped"] = [_plan_entry(p) for p in skipped_plans]
        log.warning("'%s': %s skipped for now; put the disc in again later and only %s ripped", sc.label,
                    ", ".join(p.code if p.kind == "episode" else f"title {p.title.id}" for p in skipped_plans),
                    "that is" if len(skipped_plans) == 1 else "those are")
    if sc.db and sc.db.disc_count:
        session.box_discs = sc.db.disc_count
    progress = session.box_progress()
    if progress:
        log.info("%s: %s", session.show, progress)
    if sc.db and sc.db.disc_index and sc.db.disc_count:
        result.note = f"disc {sc.db.disc_index} of {sc.db.disc_count}"
    if sc.db and sc.db.disc_count >= 2 and sc.db.disc_index == sc.db.disc_count:
        result.last_disc = True
    if not skipped_plans and sc.db and sc.db.disc_count >= 2 and sc.db.disc_index == sc.db.disc_count:  # the box's last disc
        result.warning = series.last_disc_warning(session) or result.warning
        if result.warning:
            log.warning("'%s': %s", sc.label, result.warning)
    if hold:
        session.pending_review.append(pending_entry)
        result.flagged = "episode naming waits for review"
    else:
        known_discs = KnownDiscs(cfg.state_dir / "known_discs.json")
        episodes = [{k: e.get(k) for k in ("source_file", "duration", "season", "episode", "episode_last",
                                           "episode_title", "kind", "whole_show")} for e in pending_entry["plans"]]
        have_already = {e["source_file"] for e in episodes}
        episodes = [_plan_entry(p) for p in resumed if p.title.source_file not in have_already] + episodes
        if again_plans or gaps:                      # the rest of the disc was ripped last time: kept
            new = {e["source_file"] for e in episodes}
            had = (known_discs.get(sc.content_hash, sc.label) or {}).get("episodes", [])
            episodes = [e for e in had if e.get("source_file") not in new] + episodes
        known_discs.put(sc.content_hash, sc.label, {"name": session.show, "season": session.season,
                                                    "episodes": episodes})
    store.save(session)
    log.info("%s season %d: next disc starts at episode %d", session.show, session.season, session.next_episode)
    if not hold:                                     # which episode is each title really? (its subtitles)
        from discrip import epcheck

        def check_episodes(key=_disc_key(sc)):
            try:
                epcheck.after_rip(cfg, tools, queue, key)
            except Exception as exc:  # noqa: BLE001 - only a check
                log.info("The episode check failed: %s", exc)
        threading.Thread(target=check_episodes, daemon=True, name="episode-check").start()
    if not skipped_plans and not session.pending_review \
            and series.season_complete(cfg, session, _on_the_way(queue, session) | elsewhere):
        store.end()                    # the next disc is detected afresh, not taken for this season
        result.season_done = f"{session.show} season {session.season}"
        log.info("%s season %d: all %d episodes are collected; the series session is ended", session.show,
                 session.season, series.season_length(session))
    if following is not None and not skipped_plans and not session.pending_review:
        store.start(following.show, following.season)     # the next disc goes on there
        log.info("%s season %d started on this disc: the next disc starts at episode %d", following.show,
                 following.season, following.next_episode)
    if odd and not any(p.include for p in odd) and not result.flagged:
        result.flagged = (f"{len(odd)} title{'s' if len(odd) != 1 else ''} as long as an episode "
                          f"{'were' if len(odd) != 1 else 'was'} left out: check the disc")
    _flag_read_errors(sc, result)
    return result


def _added_plans(items: list, session, done: set) -> list:
    """The plans of titles you added while the disc rips; an episode gets its name. Not the ones ripped already."""
    plans = [a.plan for a in items if a.plan is not None and title_key(a.plan.title) not in done]
    for p in plans:
        if p.kind == "episode":
            series.apply_known_titles([p], session)
        log.info("Title %d, which you added, is ripped as %s", p.title.id,
                 p.code if p.kind == "episode" else "an extra")
    return plans


def _lacking_languages(cfg, queue, session, key, sc, plans, result) -> str:
    """An episode without a language the rest of the season has: told while the disc is still at hand."""
    session.discs[key]["languages"] = {
        str(n): {kind: sorted({norm_lang(s.lang) for s in streams if s.lang})
                 for kind, streams in tracks.kept_streams(p.title, cfg.languages).items()}
        for p in plans if p.kind == "episode" for n in p.numbers}
    wanted = {"audio": [norm_lang(x) for x in cfg.languages.audio],
              "subtitle": [norm_lang(x) for x in cfg.languages.subtitles]}
    found = seasonhelp.lacking(session, key, wanted)
    if not found:
        return ""
    for n, what in found.items():
        code = f"S{session.season:02d}E{n:02d}"
        for job in result.jobs:
            if queue is not None and code in job.label:
                text = f"{what}, but the season's other episodes have it"
                queue.update(job, flag=f"{job.flag}; {text}" if job.flag else text)
    text = "; ".join(f"episode {n} has {what}" for n, what in found.items())
    text = f"{text}. The season's other episodes do have it"
    log.warning("'%s': %s", sc.label, text)
    return text


def _of_next_season(session, plan) -> bool:
    """An episode of the season after the session's (a disc with the end of one and the start of the next)."""
    return plan.kind == "episode" and session.season > 0 and plan.season == session.season + 1


def _record_next_season(store, session, key: str, label: str, plans: list):
    """The next season's episodes on this disc are remembered in that season's session. Returns it, or None."""
    numbers = sorted({n for p in plans if _of_next_season(session, p) for n in p.numbers})
    if not numbers:
        return None
    new = series.Session(session.show, session.season + 1)
    nxt = store.load(new.file_name) or getattr(session, "following", None) or new
    for f in ("year", "tmdb_id", "imdb_id", "made", "original_language", "original_title"):
        if not getattr(nxt, f):
            setattr(nxt, f, getattr(session, f))
    nxt.record_disc(key, label, numbers)
    store.save(nxt)
    return nxt


def _count_as_before(cfg, sc, session, store, disc_no: int | None, runtimes: list[int]) -> int:
    """The episodes this disc number had in the show's other seasons, when the longest title can hold as
    many of this season's length; else 0."""
    count = seasonhelp.learned_count(store.all(), session, disc_no)
    if count < 2:
        return 0
    longest = max(sc.info.titles, key=lambda t: (t.duration, -t.id)).duration
    known = sorted(m * 60 for m in runtimes if m)
    each = known[len(known) // 2] if known else longest / count
    if not cfg.series.min_episode_seconds <= each <= cfg.series.max_episode_seconds \
            or abs(longest - count * each) > TMDB_FIT * each * (1 if known else 0) + 1:
        return 0
    return count


def _year_for(cfg, name: str, duration: int | None) -> int | None:
    """A name you typed without a year: the year of the film of that name and length (TMDB, IMDb)."""
    from discrip import lookup
    found = lookup.find_movie(cfg, name, duration)
    if found and found.year:
        log.info("%s: %s from %s", name, found.year, found.source)
        return found.year
    return None


def _known_films(cfg, show: str, plans, runtimes=(), tmdb_id: int | None = None) -> bool:
    """Films of the show (TMDB) among the disc's titles, after the episode walk (drop_non_episodes).
    Only feature-length titles count (extra material never). A title that is no episode and fits a
    film is that film. A film as long as a double episode: when several titles fit as double
    episodes, the last one on the disc is the film (the episodes come first); when only one does, it
    stays two episodes with a note. Every such title is noted, so you can check it in the review.
    True when episodes changed (renumber after)."""
    from discrip import lookup
    long = [p for p in plans if p.title.duration >= FEATURE_MIN and p.title_from != "user"
            and (p.kind == "extra" or (p.kind == "episode" and p.include))]
    if not long:
        return False
    films = lookup.show_films(cfg, show, tmdb_id=tmdb_id)
    if not films:
        return False
    taken, changed = [], False

    def name(f):
        return f"{f.name}" + (f" ({f.year})" if f.year else "")

    def make_film(p, f, why=""):
        taken.append(f)
        p.kind, p.include, p.episode, p.episode_last, p.episode_title, p.title_from = "film", True, None, None, "", ""
        p.note = f"film: {name(f)}" + (f" is {f.minutes} min on TMDB" if f.minutes else "") + why
        log.info("Title %d (%s) is a film of %s: %s", p.title.id, fmt_duration(p.title.duration), show, p.note[6:])

    for p in [x for x in long if x.kind == "extra"]:             # no episode: a film if one fits
        f = lookup.pick_film(films, p.title.duration, taken)
        if f:
            make_film(p, f, "" if f.linked else "; found by the show's name only, not as one of its films: check it")
    doubles = [p for p in long if p.kind == "episode" and p.episode_last]
    for f in [f for f in films if f not in taken and f.linked]:    # only a film of the show takes a double's place
        fits = [p for p in doubles if p.kind == "episode" and lookup.pick_film([f], p.title.duration)]
        if not fits:
            continue
        if len(fits) >= 2:                                     # two "double episodes" and one is a film
            make_film(fits[-1], f, "; as long as a double episode: the last such title on the disc is "
                                   "taken for the film, check it")
            changed = True
            fits = fits[:-1]
        for p in fits:
            text = f"or the film {name(f)}? Both are {p.title.duration / 60:.0f} min: check it"
            p.note = f"{p.note}; {text}" if p.note else text
    for p in plans:                                            # a film next to a double of its length
        if p.kind == "film" and p.note.startswith("film:") and "check" not in p.note:
            twins = [e for e in plans if e.kind == "episode" and e.episode_last
                     and abs(e.title.duration - p.title.duration) <= series.PAIR_MATCH]
            if twins:
                p.note += f"; episodes {twins[0].code} are as long: check which is the film"
    return changed


def film_suggestions(cfg, show: str, plans, tmdb_id: int | None = None) -> list[tuple[str, bool]]:
    """For each film of a series box: ("Name (year)" or "", confirmed). The show's film on TMDB
    whose length fits, double-checked on IMDb: confirmed only when IMDb's length fits too (a
    film IMDb lists at another length is skipped). Each film only once per disc."""
    from discrip import lookup
    if not any(not p.episode_title for p in plans):
        return [("", False)] * len(plans)
    if all(getattr(p, "looked_up", False) for p in plans):     # already looked up before the review
        return [("", False) if p.episode_title else (p.suggested, p.suggest_ok) for p in plans]
    films = lookup.show_films(cfg, show, tmdb_id=tmdb_id)
    taken, out = [], []
    for p in plans:
        found, ok = (None, None) if p.episode_title else lookup.match_show_film(cfg, films, p.title.duration, taken)
        if found:
            taken.append(found)
            log.info("Film of %s on TMDB that fits %s: %s (%s), %s min — %s", show, fmt_duration(p.title.duration),
                     found.name, found.year or "year unknown", found.minutes,
                     "IMDb's length agrees" if ok else "not on IMDb to double-check: only a suggestion")
        out.append((f"{found.name} ({found.year})" if found and found.year else found.name if found else "", bool(ok)))
    return out


def note_film_names(cfg, show: str, plans, tmdb_id: int | None = None) -> None:
    """Before the episode review: look up the films' names now, so the review can say what was
    found (you confirm it after 'Rip these') or that nothing was found (you type the name)."""
    films = [p for p in plans if p.kind == "film" and p.include and not p.episode_title]
    if not films:
        return
    for p, (guess, ok) in zip(films, film_suggestions(cfg, show, films, tmdb_id)):
        p.suggested, p.suggest_ok, p.looked_up = guess, ok, True
        if guess:
            found = "TMDB + IMDb agree" if ok else "TMDB only, not double-checked on IMDb"
            note = f"name found: {guess} ({found}) — you confirm it after 'Rip these'"
        else:
            note = "no film name found — you type the name after 'Rip these' (or in Episode title now)"
        p.note = f"{p.note}; {note}" if p.note else note


def _name_films(cfg, ui, sc, session, plans) -> dict:
    """{title id: where and how each film of a series box is filed}: it goes to the movies folder
    under its own name (asked; remembered with the disc), with the movie preset and its poster.
    Nobody to ask: "<show> - film N", flagged so it gets its name later (Rename...)."""
    out = {}
    if not plans:
        return out
    preset_file, preset_name = cfg.handbrake.movie_preset(sc.kind)
    ext = handbrake.output_ext_for(cfg.handbrake.output_ext, preset_file, preset_name)
    suggested = film_suggestions(cfg, session.show, plans, session.tmdb_id)
    for n, (p, (guess, confirmed)) in enumerate(zip(plans, suggested), 1):
        text = p.episode_title or ui.ask_text(
            f"Film {n} of {len(plans)} on '{sc.label}' ({fmt_duration(p.title.duration)}, {p.note}): its name, "
            f"e.g. The End of Evangelion (1997)", guess) or (guess if confirmed else "")
        text = text.strip()
        flag = ""
        if text:
            display, name, year = movie_name(cfg.behavior.naming, override=text)
            if not year:
                year = _year_for(cfg, name, p.title.duration)
                display = format_name(cfg.behavior.naming, name, year)
        else:
            display, name, year = safe_name(f"{session.show} - film {n}"), "", None
            flag = f"film {n} of '{sc.label}' has no name yet: give it its name (Rename...)" + \
                   (f"; TMDB suggests {guess} (not double-checked on IMDb)" if guess else "")
        p.episode_title = text
        original, original_title, found_id = series.tmdb_info(cfg.tmdb.api_key, "movie", name, year) \
            if cfg.tmdb.api_key and name else ("", "", None)
        dst = plan_movie_outputs(cfg.paths.output_dir, display, ext, [p.title], {},
                                 id_tag(cfg.behavior.folder_ids, found_id,
                                        film_imdb_id(cfg, name, year, found_id)))[0][1]
        log.info("Film %d of %d on '%s': %s", n, len(plans), sc.label, display)
        out[p.title.id] = dict(dst=dst, display=display, name=name, year=year, flag=flag,
                               note=f"film {n} of {len(plans)}", preset_file=preset_file, preset_name=preset_name,
                               original=original,
                               title_tag=f"{display} — {original_title}" if differs(original_title, name) else "")
    return out


def series_error(problems):
    return makemkv.MakeMKVError("Episode plan has problems:\n    " + "\n    ".join(problems))


# --------------------------------------------------------------------------- review held series discs

def apply_review(cfg: Config, queue: EncodeQueue, session: series.Session, entry: dict, plans: list) -> list[str]:
    """Give a held disc its final names. Done encodes are moved; pending ones get a new target."""
    import os
    messages = []
    by_title = {e["title_id"]: e for e in entry["plans"]}
    for plan in plans:
        e = by_title.get(plan.title.id)
        if not e:
            continue
        job = queue.get(e["job_id"])
        # keep the file type the encode was planned with (with "auto" it depends on the preset)
        ext = Path(job.dst).suffix.lstrip(".") if job and Path(job.dst).suffix else \
            handbrake.output_ext_for(cfg.handbrake.output_ext, *cfg.handbrake.series_preset(None))
        final = series.episode_path(cfg, session.show, plan, ext, session.year, session.tmdb_id,
                                    session.imdb_id)
        if not plan.include:
            messages.append(f"{plan.title.source_file}: unticked, left in place ({job.dst if job else e['raw']})")
            continue
        if job is None:
            messages.append(f"{plan.title.source_file}: no queue job found")
            continue
        if job.status == "running":
            messages.append(f"{plan.title.source_file}: still encoding; review again when it's done")
            continue
        if job.status == "done" and Path(job.dst).is_file():
            final = long_path(final)
            final.parent.mkdir(parents=True, exist_ok=True)
            os.replace(job.dst, final)
        queue.update(job, dst=str(final), review="",
                     label=f"{session.show} {plan.code}" + (f" {plan.episode_title}" if plan.episode_title else ""))
        messages.append(f"{plan.code}: {final.name}")
    session.pending_review = [p for p in session.pending_review if p["disc_key"] != entry["disc_key"]]
    session.discs.setdefault(entry["disc_key"], {"label": entry.get("label", "")})["episodes"] = series.covered(
        [p for p in plans if not _of_next_season(session, p)])
    _record_next_season(series.SessionStore(cfg.state_dir), session, entry["disc_key"], entry.get("label", ""),
                        [p for p in plans if p.include])
    all_eps = [e for d in session.discs.values() for e in d.get("episodes", [])]
    if all_eps:
        session.next_episode = max(all_eps) + 1
    key = entry["disc_key"]
    KnownDiscs(cfg.state_dir / "known_discs.json").put(
        None if key.startswith("label:") else key, entry.get("label", ""), {
            "name": session.show, "season": session.season,
            "episodes": [{"source_file": p.title.source_file, "duration": p.title.duration, "season": p.season,
                          "episode": p.episode, "episode_last": p.episode_last, "episode_title": p.episode_title,
                          "kind": p.kind, "whole_show": p.whole_show}
                         for p in plans if p.include]})
    staging = series.staging_dir(cfg, session.show, session.season, *_ids(session))
    show_folder = series.show_dir(cfg, session.show, *_ids(session))
    for d in sorted(staging.glob("**/*"), reverse=True) + [staging, staging.parent]:
        if d.is_dir() and not any(d.iterdir()) and d.name != "" and d != show_folder \
                and d != Path(cfg.paths.series_dir):
            d.rmdir()
    return messages


# --------------------------------------------------------------------------- rename a session

def _renamed(text: str, old_show: str, old_season: int, new_show: str, new_season: int) -> str:
    if text.startswith(old_show):
        text = new_show + text[len(old_show):]
    return re.sub(rf"\bS{old_season:02d}E", f"S{new_season:02d}E", text, count=1)


def rename_session(cfg: Config, queue: EncodeQueue | None, store: series.SessionStore, session: series.Session,
                   show: str, season: int) -> list[str]:
    """New show name and/or season for a session, and for its queued/encoded episodes."""
    old_show, old_season = session.show, session.season
    show = show.strip()
    if not show:
        raise ValueError("The show name can't be empty")
    if (show, season) == (old_show, old_season):
        return []
    was = _ids(session)
    store.rename(session, show, season)
    if show != old_show:                    # another show has another year and id: a new folder gets the right ones
        session.year, session.tmdb_id, session.imdb_id = None, None, ""
        settle_show(cfg, session)
        store.save(session)
    ids = _ids(session)
    messages = [f"Session is now '{show}' season {season}"]
    new_dir, new_stage = series.season_dir(cfg, show, season, *ids), series.staging_dir(cfg, show, season, *ids)
    # the old folder may not be there yet, and be queued with or without the year and id
    olds = [(series.show_dir(cfg, old_show, *w), series.season_dir(cfg, old_show, old_season, *w),
             series.staging_dir(cfg, old_show, old_season, *w)) for w in (was, was[:2], ())]
    ours = set(session.discs) | {e.get("disc_key") for e in session.pending_review}
    code = re.compile(rf"\bS{old_season:02d}E\d", re.I)
    for job in list(queue.jobs if queue else []):
        dst = Path(job.dst)
        old = next((o for o in olds if dst.is_relative_to(o[0])), None)
        if old is None:
            continue
        old_root, old_dir, old_stage = old
        try:
            rel, new_base = dst.relative_to(old_stage), new_stage
        except ValueError:
            try:
                rel, new_base = dst.relative_to(old_dir), new_dir
            except ValueError:
                continue
            extra = not cfg.series.season_folders and rel.parts[:2] == (f"Season {old_season:02d}", "Extras")
            if extra:
                rel = Path(f"Season {season:02d}", *rel.parts[1:])
            elif rel.parts[0].startswith(".pending-review") or (
                    rel.parts[0].lower().startswith("season ") and len(rel.parts) > 1):
                continue                                # another season's file (or one waiting for review)
            if not extra and not cfg.series.season_folders and not code.search(rel.name) and job.disc_key not in ours:
                continue                                # the show's folder holds every season: only this one's
        parts = list(rel.parts)
        parts[-1] = _renamed(parts[-1], safe_name(old_show), old_season, safe_name(show), season)
        new_dst = new_base / Path(*parts)
        label = _renamed(job.label, old_show, old_season, show, season)
        # empty folders above the old file are removed, up to the show's folder
        levels = len(dst.relative_to(old_root).parts)
        messages.append(move_output(queue, job, new_dst, label, cleanup_levels=levels))
    for entry in session.pending_review:
        for e in entry.get("plans", []):
            if e.get("season") == old_season:
                e["season"] = season
    store.save(session)
    return messages


# --------------------------------------------------------------------------- wrong show

class ShowChoice:
    """The show you picked under **Wrong show** while the disc rips: the rip takes it before the next
    title is queued (switch_show). Safe to set from another thread."""

    def __init__(self):
        import threading
        self._lock = threading.Lock()
        self._choice = None

    def set(self, choice: dict) -> None:
        with self._lock:
            self._choice = dict(choice)

    def take(self) -> dict | None:
        with self._lock:
            choice, self._choice = self._choice, None
            return choice


def other_shows(cfg: Config, session: series.Session, query: str = "", fetch=None) -> list[dict]:
    """The Wrong show list: DiscRip's guess now (marked "now", so you can go back to it), then up to
    five other shows of that name (most voted for first), then shows newer than the discs (marked
    "newer": a show is never newer than its disc). `query`: a name, an IMDb number / link or a TMDB link."""
    query = (query or session.show).strip()
    from discrip.thediscdb import barcode_digits
    if barcode_digits(query):                    # the barcode on the box set's case
        found = barcode_candidates(cfg, query, "tv", fetch)
    elif series.tmdb_link(query):
        found = link_candidates(cfg, query, "tv", fetch)
    elif series.IMDB_ID_RE.search(query):
        found = series.tmdb_by_imdb(cfg.tmdb.api_key, "tv", query, fetch)
    else:
        found = series.tmdb_candidates(cfg.tmdb.api_key, "tv", query, fetch, limit=15)
    now, others, newer = [], [], []
    for c in found:
        if c.get("mark"):                        # a film's barcode or link: shown, never to be picked
            others.append(c)
        elif session.tmdb_id and c["id"] == session.tmdb_id:
            now.append({**c, "mark": "now"})
        elif session.made and c["year"] and c["year"] > session.made + 1:
            newer.append({**c, "mark": "newer"})
        else:
            others.append(c)
    return now + others[:5] + newer[:3]


def barcode_candidates(cfg: Config, barcode: str, kind: str, fetch=None, client=None) -> list[dict]:
    """Wrong film / Wrong show with the barcode from the case (8, 12 or 13 digits): the release's film or
    show from TheDiscDB, with TMDB's poster when TMDB has it. A film's barcode in the show list (or the
    other way round) is shown but marked, like an IMDb number of the wrong kind. [] when it's unknown."""
    from discrip.thediscdb import LookupError_, barcode_digits
    from discrip.lookup import _langs
    from discrip import identify
    digits = barcode_digits(barcode)
    try:
        hit = (client or identify.thediscdb_client(cfg)).lookup_barcode(digits)
    except LookupError_ as exc:
        log.warning("Barcode %s: TheDiscDB can't be reached (%s)", digits, exc)
        return []
    if hit is None or not hit.title:
        return []
    hit_kind = "tv" if hit.type in ("series", "tv", "show") else "movie"
    found = series.tmdb_candidates(cfg.tmdb.api_key, hit_kind, hit.title, fetch, limit=8, langs=_langs(cfg))
    same_year = [c for c in found if hit.year and c.get("year") and abs(c["year"] - hit.year) <= 1]
    found = [dict(c) for c in (same_year or found)[:1]] or [{"id": None, "name": hit.title, "year": hit.year, "original": "",
                                          "poster_path": ""}]
    where = f"{hit.release}, {hit.discs} disc{'s' if hit.discs != 1 else ''}" if hit.discs else hit.release
    for c in found:
        c["overview"] = f"By the barcode {digits} ({where or 'TheDiscDB'})." + (
            f" {c['overview']}" if c.get("overview") else "")
        if hit_kind != kind:
            c.update(id=None, mark="tv" if hit_kind == "tv" else "film",
                     overview=f"This barcode is {'a TV series' if hit_kind == 'tv' else 'a film'}, not "
                              f"{'a film' if kind == 'movie' else 'a series'}: rip the disc again and pick "
                              f"{'Series' if hit_kind == 'tv' else 'Movie'}")
    return found


def link_candidates(cfg: Config, link: str, kind: str, fetch=None) -> list[dict]:
    """Wrong film / Wrong show with a link from TMDB's website: just that film or show. A film's link in the
    show list (or the other way round) is shown but marked, like a barcode of the wrong kind."""
    from discrip.lookup import _langs
    link_kind = series.tmdb_link(link)[0]
    found = series.tmdb_by_link(cfg.tmdb.api_key, link, fetch, langs=_langs(cfg) if link_kind == "movie" else ())
    if link_kind != kind:
        for c in found:
            c.update(id=None, mark="tv" if link_kind == "tv" else "film",
                     overview=f"This link is {'a TV series' if link_kind == 'tv' else 'a film'}, not "
                              f"{'a film' if kind == 'movie' else 'a series'}: rip the disc again and pick "
                              f"{'Series' if link_kind == 'tv' else 'Movie'}")
    return found


def on_the_case(minutes: int | None, case: int) -> float | None:
    """How many minutes a film's length is from the one printed on the case (which may be the film's own, or
    the shorter one of a European DVD); None when it is too far off, or not known."""
    if not minutes or not case:
        return None
    off = min(abs(minutes - case), abs(minutes * 24 / 25 - case))
    return off if off <= 2 else None


def by_length(cfg: Config, found: list[dict], case: int, fetch=None, limit: int = 8) -> list[dict]:
    """The films as long as the case says, the closest first (each marked "fits"), then those whose length
    nobody knows. None as long as that: the first of them as they were."""
    from concurrent.futures.thread import ThreadPoolExecutor        # not from concurrent.futures: see sublang._ocr
    from discrip import lookup
    look = [c for c in found if c.get("id") and not c.get("minutes")]
    with ThreadPoolExecutor(8) as pool:
        for c, m in zip(look, pool.map(lambda c: lookup.tmdb_minutes(cfg.tmdb.api_key, c["id"], fetch), look)):
            c["minutes"] = m
    fit = sorted((c for c in found if on_the_case(c.get("minutes"), case) is not None),
                 key=lambda c: on_the_case(c["minutes"], case))
    for c in fit:
        c["fits"] = True
    return (fit + [c for c in found if not c.get("minutes")] if fit else found)[:limit]


def name_and_year(query: str) -> tuple[str, int] | None:
    """'Heat 1995' or 'Heat (1995)' -> ('Heat', 1995); None without a year at the end ('Blade Runner 2049')."""
    m = re.match(r"^(.*\S)[\s,]+\(?((?:18|19|20)\d\d)\)?$", (query or "").strip())
    if not m or int(m[2]) > time.localtime().tm_year + 1 or not any(c.isalnum() for c in m[1]):
        return None
    return m[1].rstrip(" ,"), int(m[2])


def _films_of_year(cfg: Config, query: str, minutes: int | None, fetch) -> list[dict]:
    """Wrong film, "Heat 1995": only the films called that from that year. [] when there are none, or when the number
    is part of a film's own name ("Wonder Woman 1984")."""
    name, year = name_and_year(query)
    if any(str(year) in c["name"] and not c.get("mark") for c in film_candidates(cfg, f"{name} {year} ", fetch, minutes,
                                                                                 by_year=False)):
        return []
    return [c for c in film_candidates(cfg, name, fetch, minutes, by_year=False, limit=40)
            if c["year"] == year and not c.get("mark")]


def film_candidates(cfg: Config, query: str, fetch=None, minutes: int | None = None, by_year: bool = True,
                    limit: int = 8) -> list[dict]:
    """The Wrong film list for a name (or an IMDb number / link, or a TMDB link): TMDB's films, else IMDb's (its data
    files: no posters), and last the name just as you typed it (marked "typed"), so a film nobody
    lists can still be named. [{"id", "name", "year", "original", "poster_path", "overview", "imdb"?}]
    `minutes`: the length on the back of the case; the films that long come first (by_length)."""
    from discrip import imdb
    query = (query or "").strip()
    if not query:
        return []
    from discrip.lookup import _langs
    from discrip.thediscdb import barcode_digits
    if barcode_digits(query):                    # the barcode on the case: TheDiscDB knows the release
        return barcode_candidates(cfg, query, "movie", fetch)
    if series.tmdb_link(query):
        return link_candidates(cfg, query, "movie", fetch)
    m = series.IMDB_ID_RE.search(query)
    if m:
        found = series.tmdb_by_imdb(cfg.tmdb.api_key, "movie", query, fetch, langs=_langs(cfg))
        if not found:            # the number of a TV series (Murder Drones): say so, it's no film
            shows = series.tmdb_by_imdb(cfg.tmdb.api_key, "tv", query, fetch, langs=_langs(cfg))
            for c in shows:
                log.info("Wrong film: %s is the TV series %s (%s), not a film", m.group(1), c["name"], c["year"])
                c.update(id=None, mark="tv", overview="A TV series, not a film: rip the disc again and answer "
                                                      "that it is a series (or pick Series in Mode)")
            if shows:
                return shows
    elif by_year and name_and_year(query) and (of_year := _films_of_year(cfg, query, minutes, fetch)):
        return of_year
    else:
        found = series.tmdb_candidates(cfg.tmdb.api_key, "movie", query, fetch, limit=max(limit, 20 if minutes else 8),
                                       langs=_langs(cfg))
    if not found and cfg.imdb.enabled:
        hits = [t for t in imdb.search(cfg.cache_dir, query, "movie")][:40 if minutes else limit] if not m else []
        found = [{"id": None, "name": t.title, "year": t.year, "original": "", "poster_path": "",
                  "overview": f"IMDb · {t.minutes} min" if t.minutes else "IMDb", "imdb": t.imdb_id,
                  "minutes": t.minutes} for t in hits]
    if minutes and not m:
        found = by_length(cfg, found, minutes, fetch)
    if not m:
        typed = name_and_year(query) if by_year and not found else None
        _, name, year = movie_name(cfg.behavior.naming, override="{} ({})".format(*typed) if typed else query)
        if not any(c["name"].casefold() == name.casefold() and (not year or c["year"] == year) for c in found):
            found.append({"id": None, "name": name, "year": year, "original": "", "poster_path": "",
                          "overview": "Just as you typed it", "mark": "typed"})
    return found


def remember_film(cfg: Config, job, choice: dict) -> None:
    """Wrong film: the disc remembers the film picked (known_discs.json, by the job's disc), so the
    next time it goes in it gets that name without asking: the main film's name, or a second
    film's when the job is one."""
    if not getattr(job, "disc_key", "") or not getattr(job, "title_key", ""):
        return
    from discrip import filmguess
    known = KnownDiscs(cfg.state_dir / "known_discs.json")
    content_hash = None if job.disc_key.startswith("label:") else job.disc_key
    label = job.disc_key[6:] if content_hash is None else ""
    entry = dict(known.get(content_hash, label) or {})
    source_file, _, duration = job.title_key.rpartition("|")
    this = {"source_file": source_file, "duration": int(duration) if duration.isdigit() else None}
    same = lambda t: t.get("source_file", "") == this["source_file"] and t.get("duration") == this["duration"]
    films = entry.get("films", [])
    if any(same(f) for f in films):
        for f in films:
            if same(f):
                f.update(name=choice["name"], year=choice.get("year"))
    else:
        if not any(same(t) for t in entry.get("titles", [])):
            entry["titles"] = [this]
        entry.update(name=choice["name"], year=choice.get("year"), source="wrong film")
        filmguess.Clues(cfg.state_dir).corrected(job.disc_key, choice["name"])     # that clue is trusted less
        if choice.get("id") and cfg.tmdb.api_key:           # the box it is from (asks TMDB, so in the background)
            import threading
            from discrip import filmbox
            threading.Thread(target=filmbox.remember, args=(cfg, choice["id"], job.disc_key, label), daemon=True,
                             name="film-box").start()
    entry.setdefault("films", films)
    known.put(content_hash, entry.get("label") or label, entry)
    log.info("  this disc is remembered as %s (%s)", choice["name"], choice.get("year") or "year unknown")


def rename_film(cfg: Config, queue, job, old_name: str, choice: dict) -> str:
    """Wrong film: one film job of the disc gets the film picked (its folder too, with the new film's
    ids: "Jeff Dunham - Minding the Monsters (2012) [imdbid-tt2461736]"). An edition keeps its
    " - Extended" ending. A file already encoded is moved; one encoding now moves when it's done."""
    from discrip.jobqueue import move_output_later
    from discrip.naming import strip_id
    name, year = choice["name"], choice.get("year")
    display = format_name(cfg.behavior.naming, name, year)
    old = Path(job.dst)
    if job.kind == "extra":                        # Film (1999)/Extras/Title 5.mkv: only its film's folder changes
        folder = old.parent.parent
        if strip_id(folder.name) != safe_name(old_name):
            return f"{job.label}: stays where it is"
        tmdb_id = choice.get("id")
        imdb_id = choice.get("imdb") or film_imdb_id(cfg, name, year, tmdb_id)
        new = folder.parent / (safe_name(display) + id_tag(cfg.behavior.folder_ids, tmdb_id, imdb_id))
        return move_output_later(queue, job, new / old.parent.name / old.name, cleanup_levels=2,
                                 label=safe_name(display) + job.label[len(safe_name(old_name)):])
    ending = old.stem[len(safe_name(old_name)):] if old.stem.startswith(safe_name(old_name)) else ""
    folder = old.parent
    own_folder = strip_id(folder.name) == safe_name(old_name)
    if own_folder:
        tmdb_id = choice.get("id")
        imdb_id = choice.get("imdb") or film_imdb_id(cfg, name, year, tmdb_id)
        folder = folder.parent / (safe_name(display) + id_tag(cfg.behavior.folder_ids, tmdb_id, imdb_id))
    new = folder / f"{safe_name(display + ending)}{old.suffix}"
    queue.update(job, sure="")                     # you said which film it is
    return move_output_later(queue, job, new, label=new.stem, cleanup_levels=1 if own_folder else 0)


_JOB_CODE_RE = re.compile(r"\bS(\d{2})E(\d{2,3})(?:-E(\d{2,3}))?\b")


SHOW_CHANGES_DIR = "show-changes"
_JOB_FIELDS = ("dst", "label", "title_tag", "original_language", "move_to", "move_levels")


def _season_jobs(cfg: Config, queue: EncodeQueue | None, show: str, season: int, year: int | None = None,
                 tmdb_id: int | None = None, imdb_id: str = ""):
    """[(job, first, last, cleanup levels)] for every episode of `show` season `season` in the queue
    whose file is (or goes) in that show's folder."""
    # the folder may not be there yet, and be queued with or without the year and id
    roots = {series.show_dir(cfg, show, year, tmdb_id, imdb_id), series.show_dir(cfg, show, year, tmdb_id),
             series.show_dir(cfg, show)}
    series_root = Path(cfg.paths.series_dir)
    out = []
    for job in list(queue.jobs if queue else []):
        if job.kind not in ("episode", "cut") or not job.label.startswith(show):
            continue
        if not any(Path(job.move_to or job.dst).is_relative_to(root) for root in roots):
            continue
        m = _JOB_CODE_RE.search(job.label)
        if not m or int(m.group(1)) != season:
            continue
        try:
            levels = max(len(Path(job.dst).relative_to(series_root).parts) - 1, 1)
        except ValueError:
            levels = 1
        out.append((job, int(m.group(2)), int(m.group(3)) if m.group(3) else None, levels))
    return out


def show_change_preview(cfg: Config, queue: EncodeQueue | None, session: series.Session) -> dict:
    """What a show change touches: {"done": files already in your library, "encoding", "waiting",
    "folder"}; for the question before anything is renamed."""
    jobs = _season_jobs(cfg, queue, session.show, session.season, *_ids(session))
    return {"done": sum(j.status == DONE for j, *_ in jobs),
            "encoding": sum(j.status == "running" for j, *_ in jobs),
            "waiting": sum(j.status not in (DONE, "running") for j, *_ in jobs),
            "folder": str(series.show_dir(cfg, session.show, *_ids(session)))}


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _put_back_text(files: dict, folder: Path) -> None:
    """Write each file back as it was ({name: text, or None = it wasn't there})."""
    for name, text in files.items():
        p = folder / name
        try:
            if text is None:
                p.unlink(missing_ok=True)
            else:
                folder.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8")
        except OSError as exc:
            log.error("Couldn't put back %s: %s", p, exc)


def _move_back(moved) -> list[Path]:
    """Undo file moves [(old, new)], newest first. Returns the files that couldn't be moved back."""
    import os
    from discrip.jobqueue import _remove_empty_dirs
    stuck = []
    for old, new in reversed(moved):
        try:
            old.parent.mkdir(parents=True, exist_ok=True)
            os.replace(new, old)
            _remove_empty_dirs(new.parent, 2)
        except OSError as exc:
            log.error("Couldn't move %s back to %s: %s", new, old, exc)
            stuck.append(new)
    return stuck


def _check_moves(cfg: Config, moves, also_new=()) -> None:
    """Before anything is renamed: every file there, no new name taken, the library reachable.
    moves: [(old, new)] files to move; also_new: names that files still being made will get.
    Raises ValueError (nothing changed)."""
    series_root = Path(cfg.paths.series_dir)
    if moves and not series_root.is_dir():
        raise ValueError(f"{series_root} can't be reached (is the drive connected?); nothing changed")
    missing = [old for old, _ in moves if not old.is_file()]
    if missing:
        raise ValueError(f"{len(missing)} file(s) are not where they should be, e.g. {missing[0]}; nothing changed")
    olds = {old for old, _ in moves}
    news = [new for _, new in moves] + [Path(n) for n in also_new]
    seen, taken = set(), []
    for new in news:
        if new in seen or (new.exists() and new not in olds):
            taken.append(new)
        seen.add(new)
    if taken:
        raise ValueError(f"{len(taken)} new name(s) are taken already, e.g. {taken[0]}: no file is renamed onto "
                         "another; nothing changed")


def _retitle(tools, path: Path, title: str) -> None:
    from discrip import tracknames
    if tools is not None and getattr(tools, "mkvmerge", None) is not None and title and path.is_file():
        if not tracknames.set_file_title(tools.mkvmerge, path, title):
            log.info("Couldn't set the title inside %s", path.name)


def switch_show(cfg: Config, queue: EncodeQueue | None, store: series.SessionStore, session: series.Session,
                choice: dict, plans: list | None = None, tools=None) -> tuple[series.Session, list[str]]:
    """The disc is another show than DiscRip guessed: `choice` ({"name", "year", "id"}) becomes the
    session's show, with that show's episode titles, and every episode of this season in the queue
    (waiting, being encoded or done) gets the new name, and the new title inside the file; a file
    being encoded is moved when it's done. plans: a running rip's plans, so the titles still to come
    get the new names too. All or nothing: every move is checked first (the files are there, no new
    name is taken, the library is reachable), and if one fails partway the moved files go back and
    the session is as it was (ValueError). The change is kept in an undo file (undo_show_change).
    Returns the session (another object when that show already had a session: this one joins it)."""
    import copy
    import os
    import time
    from discrip.jobqueue import _remove_empty_dirs
    old_show, season = session.show, session.season
    name = (choice.get("name") or old_show).strip()
    msgs = []

    # 1. the new show's data, worked out on a copy: nothing is written yet
    new = copy.deepcopy(session)
    new.show = name
    new.year, new.tmdb_id = choice.get("year"), choice.get("id")
    new.imdb_id = choice.get("imdb") or show_imdb_id(cfg, new.show, new.year, new.tmdb_id)
    new.episode_titles, new.titles_source = {}, ""
    new.original_language = new.original_title = ""
    new.episode_runtimes = []
    series.fill_titles(new, cfg)
    if cfg.tmdb.api_key and new.tmdb_id:
        new.original_language, new.original_title = series.tmdb_original(
            cfg.tmdb.api_key, "tv", new.show, new.year, new.tmdb_id)
    other = store.load(series.Session(name, season).file_name) if name != old_show else None
    if other is not None:                           # that show has a session already: this one joins it
        other.discs.update(session.discs)
        other.pending_review += copy.deepcopy(session.pending_review)
        other.next_episode = max(other.next_episode, session.next_episode)
        made = [x for x in (other.made, session.made) if x]
        other.made = min(made) if made else None
        for f in ("year", "tmdb_id", "imdb_id", "episode_titles", "titles_source", "original_language", "original_title",
                  "episode_runtimes"):
            setattr(other, f, getattr(new, f))
        new = other

    def titles_for(numbers):
        names = [new.episode_titles.get(str(n), "") for n in numbers]
        return " / ".join(names) if all(names) else (names[0] if names else "")

    for entry in new.pending_review:                # discs waiting for review
        for e in entry.get("plans", []):
            if e.get("kind", "episode") == "episode" and e.get("episode"):
                last = e.get("episode_last") or e["episode"]
                e["episode_title"] = titles_for(range(e["episode"], last + 1))

    # 2. every file's new name
    changes = []
    for job, first, last, levels in _season_jobs(cfg, queue, old_show, season, *_ids(session)):
        title = titles_for(range(first, (last or first) + 1))
        if job.kind == "cut":                       # "Last Forever - Alternative Cut": the version stays in the name
            title = " - ".join(x for x in (title, re.split(r"\s[-∙]\s", Path(job.dst).stem)[-1]) if x)
        plan = series.EpisodePlan(None, True, season, first, title, job.kind, episode_last=last)
        dst = Path(job.dst)
        final = series.episode_path(cfg, new.show, plan, dst.suffix.lstrip(".") or "mkv", *_ids(new))
        held = job.status == HELD or bool(job.review) or ".pending-review" in dst.parts
        new_dst = series.staging_dir(cfg, new.show, season, *_ids(new)) / final.name if held else final
        label = f"{new.show} {plan.code}" + (f" {plan.episode_title}" if plan.episode_title else "")
        changes.append({"job": job, "dst": new_dst, "label": label, "tag": _episode_title_tag(new, plan),
                        "levels": levels, "move": job.status == DONE and dst.is_file() and new_dst != dst})

    # 3. check every move before the first one
    moves = [(Path(c["job"].dst), c["dst"]) for c in changes if c["move"]]
    later = [c["dst"] for c in changes if not c["move"] and c["dst"] != Path(c["job"].dst)]
    _check_moves(cfg, moves, later)

    # 4. do it, or put everything back
    was_active = (a := store.active()) is not None and a.file_name == session.file_name
    names = {session.file_name, new.file_name, "active.json"}
    sessions_before = {n: _read_text(store.dir / n) for n in names}
    jobs_before = {c["job"].id: {f: getattr(c["job"], f) for f in _JOB_FIELDS} for c in changes}
    moved = []
    try:
        for old, dst in moves:
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(old, dst)
            moved.append((old, dst))
        store.save(new)
        if new.file_name != session.file_name:
            (store.dir / session.file_name).unlink(missing_ok=True)
        if was_active or other is not None:
            store.start(new.show, season)
        for c in changes:
            job = c["job"]
            fields = {} if job.status == DONE else {"original_language": new.original_language, "title_tag": c["tag"]}
            if job.status == "running":             # renamed now, moved when its encode is done
                queue.update(job, label=c["label"], move_levels=c["levels"],
                             move_to=str(c["dst"]) if c["dst"] != Path(job.dst) else "", **fields)
                msgs.append(f"{c['label']}: moved to {c['dst']} when its encode is done")
            else:
                queue.update(job, dst=str(c["dst"]), label=c["label"], **fields)
                msgs.append(f"{c['label']}: {c['dst']}")
    except OSError as exc:
        stuck = _move_back(moved)
        for c in changes:
            queue.update(c["job"], **jobs_before[c["job"].id])
        _put_back_text(sessions_before, store.dir)
        raise ValueError(f"Renaming stopped partway ({exc}); "
                         + (f"{len(stuck)} file(s) couldn't be moved back, see the log" if stuck
                            else "everything was put back, nothing changed")) from exc
    for old, _ in moved:
        c = next(c for c in changes if Path(jobs_before[c["job"].id]["dst"]) == old)
        _remove_empty_dirs(old.parent, c["levels"])
    for p in plans or []:                           # titles still to rip
        if p.kind == "episode" and p.title_from not in ("thediscdb", "user"):
            p.episode_title, p.title_from = "", ""
    series.apply_known_titles(plans or [], new)
    for c in changes:                               # the title inside a finished file
        if c["job"].status == DONE:
            _retitle(tools, c["dst"], c["tag"] or c["label"])
    msgs.insert(0, f"The show is now {new.show}" + (f" ({new.year})" if new.year else "")
                + f": {len(new.episode_titles)} episode titles")

    # 5. the undo file
    try:
        folder = Path(cfg.state_dir) / SHOW_CHANGES_DIR
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() % 10**9:09d}"   # two in one second: both kept
        (folder / f"{stamp}.json").write_text(json.dumps({
            "when": time.strftime("%Y-%m-%d %H:%M:%S"), "from": old_show, "to": new.show, "season": season,
            "sessions": sessions_before,
            "jobs": [{"id": c["job"].id, "before": jobs_before[c["job"].id],
                      "after": {f: getattr(c["job"], f) for f in _JOB_FIELDS}} for c in changes],
            "undone": False}, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        log.warning("Couldn't keep the undo file for this show change: %s", exc)
    return new, msgs


def last_show_change(cfg: Config) -> tuple[Path, dict] | None:
    """The newest show change that can still be undone: (its file, its data)."""
    folder = Path(cfg.state_dir) / SHOW_CHANGES_DIR
    for p in sorted(folder.glob("*.json"), reverse=True) if folder.is_dir() else []:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not data.get("undone"):
            return p, data
    return None


def undo_show_change(cfg: Config, queue: EncodeQueue | None, store: series.SessionStore,
                     tools=None) -> list[str]:
    """Undo the last show change: every file back to its old name (checked first, all or nothing,
    as switch_show), its old title inside, and the season's session as it was before the change.
    Raises ValueError when there is nothing to undo or it can't be done (nothing changed)."""
    import os
    found = last_show_change(cfg)
    if found is None:
        raise ValueError("There is no show change to undo")
    path, data = found
    msgs, changes = [], []
    for j in data.get("jobs", []):
        job = queue.get(j["id"]) if queue else None
        if job is None:
            msgs.append(f"{j['after'].get('label') or j['id']}: no longer in the queue, left as it is")
            continue
        changes.append((job, j["before"], j["after"]))
    moves = [(Path(job.dst), Path(before["dst"])) for job, before, _ in changes
             if job.status == DONE and Path(job.dst) != Path(before["dst"])]
    later = [Path(before["dst"]) for job, before, _ in changes
             if job.status != DONE and Path(job.dst) != Path(before["dst"])]
    _check_moves(cfg, moves, later)
    sessions_now = {n: _read_text(store.dir / n) for n in data.get("sessions", {})}
    jobs_now = {job.id: {f: getattr(job, f) for f in _JOB_FIELDS} for job, *_ in changes}
    moved = []
    try:
        for old, back in moves:
            back.parent.mkdir(parents=True, exist_ok=True)
            os.replace(old, back)
            moved.append((old, back))
        for job, before, _ in changes:
            if job.status == "running":
                queue.update(job, label=before["label"], title_tag=before["title_tag"],
                             original_language=before["original_language"],
                             move_to=before["dst"] if Path(before["dst"]) != Path(job.dst) else "")
            else:
                queue.update(job, **before)
            msgs.append(f"{before['label']}: {before['dst']}")
        _put_back_text(data.get("sessions", {}), store.dir)
        data["undone"] = True
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        stuck = _move_back(moved)
        for job, *_ in changes:
            queue.update(job, **jobs_now[job.id])
        _put_back_text(sessions_now, store.dir)
        raise ValueError(f"Undo stopped partway ({exc}); "
                         + (f"{len(stuck)} file(s) couldn't be moved back, see the log" if stuck
                            else "everything was put back, nothing changed")) from exc
    from discrip.jobqueue import _remove_empty_dirs
    for old, _ in moved:
        _remove_empty_dirs(old.parent, 2)
    for job, before, _ in changes:
        if job.status == DONE:
            _retitle(tools, Path(before["dst"]), before["title_tag"] or before["label"])
    msgs.insert(0, f"The show is {data.get('from')} again (was {data.get('to')})")
    return msgs


__all__ = ["UI", "NonInteractiveUI", "RipOptions", "RipResult", "rip_disc", "apply_review", "rename_session",
           "HELD", "switch_show", "undo_show_change", "show_change_preview", "SkipTitle"]
