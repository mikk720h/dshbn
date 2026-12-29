"""Picking the right title(s): known_discs.json -> TheDiscDB -> heuristic scoring -> ask.

Everything here is UI-independent: when a human decision is needed the caller-supplied `ask`
callback gets the candidate table (terminal prompt in the CLI, a dialog in the GUI). Without
one (watch mode) every top candidate is ripped and the disc is flagged in the log.
"""

from __future__ import annotations

import bisect
import itertools
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from discrip.config import LanguagesConfig
from discrip.logsetup import log
from discrip.robot import DiscInfo, Title
from discrip.selection import predict_tracks
from discrip.thediscdb import DbDisc, DbTitle

class TitlePickError(Exception):
    """No usable title / invalid --title: shown to the user as-is."""


DURATION_TOLERANCE = 5        # seconds, when matching TheDiscDB titles / verifying rips
CANDIDATE_WINDOW = 0.03       # candidates must be within 3% of the longest title
CLOSE_SCORES = 15             # top two closer than this -> don't guess
MAX_CHAINS_IN_ORDER = 3       # see segment_chains()
FEATURE_MIN = 60 * 60         # a second film on the disc is at least this long
LONG_EXTRA_FILM = 0.75        # the film is at least this share of an extra that is longer than it
SAME_FILM_OVERLAP = 0.2       # titles sharing more of their segments than this are cuts of one film
FILM_MIN_CHAPTERS = 6         # a film has chapters; a long extra (documentary, interview) often has few
AP_VIDEO_ASPECT = 20          # MakeMKV stream attribute: "16:9"
AP_VIDEO_SIZE = 19            # MakeMKV stream attribute: "1920x1080"


# --------------------------------------------------------------------------- segment analysis

def segment_chains(segments: list[int]) -> int:
    """Minimum number of rising sequences that cover the map (= longest strictly falling run).

    Real playlists are 1-3: plain order, small local swaps, or seamless branching that
    interleaves two cuts (Alien BD: theatrical 2, director's cut 2). Obfuscated fake playlists
    scramble the same segments: a random 31-segment order needs ~11.
    """
    tails: list[int] = []
    for x in (-s for s in segments):
        i = bisect.bisect_left(tails, x)
        if i == len(tails):
            tails.append(x)
        else:
            tails[i] = x
    return len(tails)


def in_order(title: Title) -> bool | None:
    segs = title.segments
    if len(segs) < 4:
        return None  # too short to tell
    return segment_chains(segs) <= MAX_CHAINS_IN_ORDER


def find_play_all(titles: list[Title], min_part: int = 600, tolerance: float = 0.02) -> set[int]:
    """Ids of titles that are other titles strung together ('play all').

    A title is play-all when >= 2 shorter titles (each >= min_part s) add up to its length
    (within 2% / 60 s) and, where segment maps are known, all their segments belong to it.
    """
    result = set()
    for big in titles:
        big_segs = set(big.segments)
        parts = [t for t in titles if t.id != big.id and min_part <= t.duration < big.duration * 0.95
                 and (not big_segs or not t.segments or set(t.segments) <= big_segs)]
        parts = sorted(parts, key=lambda t: -t.duration)[:14]
        slack = max(60, big.duration * tolerance)
        if _sums_to(parts, big.duration, slack):
            result.add(big.id)
    return result


def _sums_to(parts: list[Title], target: int, slack: float) -> bool:
    for r in range(2, len(parts) + 1):
        for combo in itertools.combinations(parts, r):
            if abs(sum(t.duration for t in combo) - target) <= slack:
                return True
    return False


DUPLICATE_SECONDS = 2   # a real duplicate plays the same video, so it is as long as the title it copies


def same_video(a: Title, b: Title) -> bool:
    """As long (within 2 s) and as big (to the byte, when MakeMKV says) as each other: what a real copy
    is. Two different episodes of the same length still differ in size."""
    if abs(a.duration - b.duration) > DUPLICATE_SECONDS:
        return False
    return not (a.size_bytes and b.size_bytes) or a.size_bytes == b.size_bytes


def duplicates(titles: list[Title]) -> dict[int, int]:
    """{duplicate id: id it duplicates} for titles with identical segment maps, the same length and
    the same size (keep lowest id). Length and size count too: on a DVD each title numbers its own
    cells, so four different episodes can all have the map "1-9,10"."""
    seen: dict[str, list[Title]] = {}
    dup: dict[int, int] = {}
    for t in sorted(titles, key=lambda t: t.id):
        key = t.segment_map
        if not key or len(t.segments) < 2:
            continue
        same = next((o for o in seen.get(key, []) if same_video(o, t)), None)
        if same is not None:
            dup[t.id] = same.id
        else:
            seen.setdefault(key, []).append(t)
    return dup


def other_angles(titles: list[Title]) -> dict[int, int]:
    """{title id: angle 1's title id} for the second and later angles of one playlist: the same film with other
    words in the picture (its opening and end titles in another language). A player starts with angle 1."""
    first = {t.source_file: t for t in titles if t.angle == 1}
    return {t.id: first[t.source_file].id for t in titles if t.angle > 1 and t.source_file in first
            and abs(t.duration - first[t.source_file].duration) <= DUPLICATE_SECONDS}


def long_extras(titles: list[Title], langs: LanguagesConfig) -> dict[int, int]:
    """{title id: the film's id} for a bonus feature that is longer than the film (Ernest & Celestine: the film's
    storyboards, 5 minutes longer, French stereo only). It has none of your languages, while a film-length title
    with other video has one, sound at least as good and a richer picture."""
    from discrip.tracks import _channels

    def sound(t: Title) -> int:
        return max((_channels(s) for s in t.streams if s.type == "audio"), default=0)

    def wanted(t: Title) -> bool:
        return any(d.keep for d in predict_tracks(t, langs) if d.stream.type == "audio")

    long_titles = [t for t in titles if t.duration >= FEATURE_MIN and t.size_bytes]
    films = [t for t in long_titles if t.chapters >= FILM_MIN_CHAPTERS and wanted(t)]
    out = {}
    for t in long_titles:
        if not any(s.type == "audio" for s in t.streams) or wanted(t):
            continue
        film = next((f for f in films if t.duration * LONG_EXTRA_FILM <= f.duration < t.duration
                     and (overlap := segment_overlap(t, f)) is not None and overlap <= SAME_FILM_OVERLAP
                     and sound(f) >= sound(t) and f.size_bytes / f.duration > t.size_bytes / t.duration), None)
        if film is not None:
            out[t.id] = film.id
    return out


# --------------------------------------------------------------------------- candidates

SHORTER = "shorter than main candidates"
LONG_EXTRA = "an extra longer than the film, not in your languages"

@dataclass
class Candidate:
    title: Title
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    in_order: bool | None = None
    audio_langs: list[str] = field(default_factory=list)
    sub_langs: list[str] = field(default_factory=list)
    db: DbTitle | None = None
    skip: str = ""          # "play all" | "duplicate of N" | "extra" ... (shown in the table)

    @property
    def db_name(self) -> str:
        return self.db.item_title if self.db else ""


def match_db_titles(info: DiscInfo, db: DbDisc) -> dict[int, DbTitle]:
    """title id -> DbTitle, joined on the source playlist and checked against the duration."""
    by_src: dict[str, list[DbTitle]] = {}
    for dt in db.titles:
        if dt.source_file:
            by_src.setdefault(dt.source_file.lower(), []).append(dt)
    out = {}
    for t in info.titles:
        for dt in by_src.get(t.source_file.lower(), []):
            if not dt.duration or abs(dt.duration - t.duration) <= DURATION_TOLERANCE:
                out[t.id] = dt
                break
    # a playlist by another name: the only title with the same length and the same number of chapters is it
    used = {id(dt) for dt in out.values()}
    for dt in db.titles:
        if id(dt) in used or dt.chapters < 2 or not dt.duration:
            continue
        same = [t for t in info.titles if t.id not in out and t.chapters == dt.chapters
                and abs(dt.duration - t.duration) <= DURATION_TOLERANCE]
        if len(same) == 1:
            out[same[0].id] = dt
            log.info("TheDiscDB's %s is title %d here (%s): the same length and %d chapters", dt.source_file or "title",
                     same[0].id, same[0].source_file, dt.chapters)
    return out


def score_titles(info: DiscInfo, langs: LanguagesConfig, min_length: int,
                 db_map: dict[int, DbTitle] | None = None) -> list[Candidate]:
    """All titles >= min_length, scored; skipped ones (play-all, duplicates, outside the 3%
    window) are included with .skip set so the table can show why."""
    db_map = db_map or {}
    long_titles = [t for t in info.titles if t.duration >= min_length]
    play_all = find_play_all(info.titles)
    dups = duplicates(long_titles)
    angles = other_angles(long_titles)
    extras = long_extras([t for t in long_titles if t.id not in play_all], langs)
    for extra, film in extras.items():
        log.info("Title %d is longer than title %d, but has none of your languages and is no better: an extra", extra, film)
    pool = [t for t in long_titles if t.id not in {*play_all, *dups, *angles, *extras}]
    longest = max((t.duration for t in pool), default=0)

    out = []
    for t in long_titles:
        c = Candidate(t, db=db_map.get(t.id))
        decisions = predict_tracks(t, langs)
        c.audio_langs = sorted({d.stream.lang or "und" for d in decisions if d.keep and d.stream.type == "audio"})
        c.sub_langs = sorted({d.stream.lang or "und" for d in decisions if d.keep and d.stream.type == "subtitle"})
        if t.id in play_all:
            c.skip = "play all"
        elif t.id in dups:
            c.skip = f"duplicate of {dups[t.id]}"
        elif t.id in angles:
            c.skip = f"angle {t.angle} of title {angles[t.id]}"
            log.info("Title %d is angle %d of title %d: angle 1 is taken, as a player does", t.id, t.angle, angles[t.id])
        elif t.id in extras:
            c.skip = LONG_EXTRA
        elif t.duration < longest * (1 - CANDIDATE_WINDOW):
            c.skip = SHORTER
        c.in_order = in_order(t)
        if c.in_order is True:
            c.score += 50
            c.reasons.append("segments in order")
        elif c.in_order is False:
            c.score -= 30
            c.reasons.append(f"segments scrambled ({segment_chains(t.segments)} chains)")
        if any(lang in langs.audio for lang in c.audio_langs):
            c.score += 10
            c.reasons.append("wanted audio")
        if any(lang in langs.subtitles for lang in c.sub_langs):
            c.score += 5
            c.reasons.append("wanted subtitles")
        if t.chapters <= 1:
            c.score -= 5
            c.reasons.append("0-1 chapters")
        else:
            c.score += min(t.chapters, 20) * 0.5
        out.append(c)
    return sorted(out, key=lambda c: (bool(c.skip), -c.score, c.title.id))


# --------------------------------------------------------------------------- known discs

class KnownDiscs:
    """known_discs.json: final choices keyed by ContentHash (or 'label:<LABEL>' if unmounted)."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    @staticmethod
    def key(content_hash: str | None, label: str) -> str:
        return content_hash.upper() if content_hash else f"label:{label}"

    def get(self, content_hash: str | None, label: str) -> dict | None:
        data = self._load()
        return data.get(self.key(content_hash, label))

    def put(self, content_hash: str | None, label: str, entry: dict) -> None:
        data = self._load()
        entry = dict(entry, label=label, saved=time.strftime("%Y-%m-%d %H:%M:%S"))
        data[self.key(content_hash, label)] = entry
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)


def find_by_source(info: DiscInfo, source_file: str, duration: int | None) -> Title | None:
    for t in info.titles:
        if t.source_file.lower() == source_file.lower() and (
                not duration or abs(t.duration - duration) <= DURATION_TOLERANCE):
            return t
    return None


# --------------------------------------------------------------------------- decision

AskFn = Callable[[list[Candidate], str], list[int] | None]  # (candidates, why) -> title ids


@dataclass
class Film:
    """Another film on the same disc (a double feature), ripped and named on its own."""
    title: Title
    name: str = ""
    year: int | None = None
    flag: str = ""                    # e.g. "nobody named it"
    tmdb_id: int | None = None


@dataclass
class Pick:
    titles: list[Title]
    source: str                       # override | known | thediscdb | score | ask | ambiguous
    name: str = ""                    # movie name if known (TheDiscDB / known_discs)
    year: int | None = None
    flagged: str = ""                 # set when we ripped several because we couldn't decide
    candidates: list[Candidate] = field(default_factory=list)
    films: list[Film] = field(default_factory=list)   # other films on the disc (known_discs.json)


def segment_overlap(a: Title, b: Title) -> float | None:
    """How much of the smaller title's segments the other one shares (0..1); None when unknown."""
    sa, sb = set(a.segments), set(b.segments)
    if not sa or not sb:
        return None
    return len(sa & sb) / min(len(sa), len(sb))


def is_other_film(main: Title, t: Title, min_length: int = FEATURE_MIN) -> bool:
    """Feature length and none of `main`'s video: a second film, not another cut of it."""
    overlap = segment_overlap(main, t)
    return t.id != main.id and t.duration >= min_length and overlap is not None and overlap <= SAME_FILM_OVERLAP


def video_height(t: Title) -> int:
    for st in t.streams:
        if st.type == "video":
            size = st.attrs.get(AP_VIDEO_SIZE, "")
            if "x" in size:
                try:
                    return int(size.lower().split("x")[1])
                except ValueError:
                    return 0
    return 0


def aspect(t: Title) -> float:
    """1.78 for a widescreen picture, 1.33 for the old square shape, 0 when MakeMKV doesn't say."""
    for st in t.streams:
        if st.type == "video":
            w, _, h = st.attrs.get(AP_VIDEO_ASPECT, "").partition(":")
            try:
                return float(w) / float(h)
            except (ValueError, ZeroDivisionError):
                return 0.0
    return 0.0


SQUARE = "the same film in the old square shape"


def square_out(cands: list[Candidate]) -> None:
    """The film in both widescreen and the old square shape on one DVD: widescreen it is. Only when the two are as long
    as each other, so an open question about cuts stays one."""
    live = [c for c in cands if not c.skip]
    wide = [c for c in live if aspect(c.title) >= 1.7]
    for c in live:
        if 0 < aspect(c.title) < 1.4:
            twin = next((w for w in wide if abs(w.title.duration - c.title.duration) <= 0.01 * w.title.duration
                         and set(c.audio_langs) <= set(w.audio_langs) | {"und"}), None)
            if twin:
                c.skip = SQUARE
                log.info("Title %d is title %d in the old square shape: widescreen is taken", c.title.id, twin.title.id)


def extra_reason(c: Candidate, main: Candidate | None) -> str:
    """Why a long title is a bonus feature rather than another film ("" when it may be a film):
    TheDiscDB calls it an extra, it has few chapters, it lacks the film's dubs, or its picture is
    smaller than the film's (an SD documentary on a Blu-ray)."""
    if c.db and c.db.item_type and c.db.item_type.lower() != "mainmovie":
        return f"TheDiscDB lists it as {c.db.item_type.lower()}"
    if c.title.chapters < FILM_MIN_CHAPTERS:
        return f"only {c.title.chapters} chapter(s)"
    if main is None:
        return ""
    missing = [lang for lang in main.audio_langs if lang != "und" and lang not in c.audio_langs]
    if missing:
        return f"no {', '.join(missing)} audio like the film has"
    h, main_h = video_height(c.title), video_height(main.title)
    if h and main_h and h < main_h:
        return f"smaller picture than the film ({h}p vs {main_h}p)"
    return ""


def other_films(main: Title, cands: list[Candidate], min_length: int = FEATURE_MIN) -> list[Title]:
    """Titles that look like further films on a double-feature disc (one per film: its other cuts
    are left out). Play-all titles, duplicates, scrambled fake playlists and long extras
    (see extra_reason) never count."""
    main_c = next((c for c in cands if c.title.id == main.id), None)
    out: list[Title] = []
    for c in cands:
        t = c.title
        if c.skip and c.skip != SHORTER:
            continue
        if c.in_order is False or not is_other_film(main, t, min_length):
            continue
        why = extra_reason(c, main_c)
        if why:
            log.info("Title %d (%s) is long but looks like an extra, not another film: %s", t.id,
                     t.source_file, why)
            continue
        if any((segment_overlap(o, t) or 0) > SAME_FILM_OVERLAP for o in out):
            continue                       # a cut of a film already found
        out.append(t)
    return out


def _cut_choice(mains: list[tuple[Title, DbTitle]], preferred: str) -> tuple[Title, DbTitle] | None:
    if preferred == "theatrical":
        named = [m for m in mains if "theatrical" in m[1].item_title.lower()]
        return named[0] if named else min(mains, key=lambda m: m[0].duration)
    if preferred == "extended":
        words = ("extended", "director", "unrated", "uncut", "ultimate", "special")
        named = [m for m in mains if any(w in m[1].item_title.lower() for w in words)]
        return named[0] if named else max(mains, key=lambda m: m[0].duration)
    return None


def pick_titles(info: DiscInfo, *, langs: LanguagesConfig, min_length: int, mode: str = "longest",
                content_hash: str | None = None, db: DbDisc | None = None,
                known: KnownDiscs | None = None, override: list[int] | None = None,
                preferred_cut: str = "ask", ask: AskFn | None = None) -> Pick:
    label = info.label
    db_map = match_db_titles(info, db) if db else {}
    cands = score_titles(info, langs, min_length, db_map)

    # --title overrides everything
    if override:
        chosen = [t for t in info.titles if t.id in override]
        missing = set(override) - {t.id for t in chosen}
        if missing:
            raise TitlePickError(f"title(s) {sorted(missing)} not on this disc; valid: {[t.id for t in info.titles]}")
        return Pick(chosen, "override", candidates=cands)

    if mode == "all":
        chosen = [c.title for c in cands if not c.skip] or [c.title for c in cands]
        return Pick(chosen, "all", candidates=cands)

    # 1. known_discs.json
    if known and mode != "ask":
        entry = known.get(content_hash, label)
        if entry:
            chosen = [t for t in (find_by_source(info, s["source_file"], s.get("duration"))
                                  for s in entry.get("titles", [])) if t]
            films = [Film(t, f.get("name", ""), f.get("year"))
                     for f in entry.get("films", [])
                     for t in [find_by_source(info, f["source_file"], f.get("duration"))] if t]
            if chosen and len(chosen) == len(entry.get("titles", [])) and len(films) == len(entry.get("films", [])):
                log.info("Known disc: using saved choice %s", ", ".join(t.source_file for t in chosen))
                saved = entry.get("name", "")
                if saved and not entry.get("year") and is_label_name(saved, label):
                    saved = ""                # only the label's own name (saved before v0.8.5): the name is looked up again
                return Pick(chosen, "known", saved, entry.get("year"), candidates=cands, films=films)
            log.warning("known_discs.json entry for this disc no longer matches its titles; ignoring it")

    # 2. TheDiscDB
    if db and mode != "ask":
        mains = [(t, db_map[t.id]) for t in info.titles
                 if t.id in db_map and db_map[t.id].item_type.lower() == "mainmovie"]
        if len(mains) == 1:
            log.info("TheDiscDB: main feature is title %d (%s, %s)", mains[0][0].id,
                     mains[0][0].source_file, mains[0][1].item_title)
            return Pick([mains[0][0]], "thediscdb", db.media_title, db.year, candidates=cands)
        if len(mains) > 1 and preferred_cut == "all":
            log.info("TheDiscDB: %d cuts; preferred_cut = all -> ripping every cut (%s)", len(mains),
                     ", ".join(f"{t.id}: {d.item_title}" for t, d in mains))
            return Pick([t for t, _ in mains], "thediscdb", db.media_title, db.year, candidates=cands)
        if len(mains) > 1:
            names = ", ".join(f"{t.id}: {d.item_title}" for t, d in mains)
            choice = _cut_choice(mains, preferred_cut)
            if choice:
                log.info("TheDiscDB: %d cuts (%s); preferred_cut = %s -> title %d",
                         len(mains), names, preferred_cut, choice[0].id)
                return Pick([choice[0]], "thediscdb", db.media_title, db.year, candidates=cands)
            ids = ask([c for c in cands if c.title.id in {t.id for t, _ in mains}],
                      f"TheDiscDB lists {len(mains)} cuts of the movie") if ask else None
            if ids:
                return Pick([t for t in info.titles if t.id in ids], "ask", db.media_title, db.year, candidates=cands)
            log.warning("Several cuts (%s) and nobody to ask: ripping all of them", names)
            return Pick([t for t, _ in mains], "ambiguous", db.media_title, db.year,
                        flagged=f"several cuts on disc: {names}", candidates=cands)
        if db.titles:
            log.warning("TheDiscDB knows this disc but none of its main-feature playlists match; scoring instead")

    # 3. heuristic scoring
    if mode != "ask":
        square_out(cands)
    live = [c for c in cands if not c.skip]
    if not live:
        raise TitlePickError(f"no title on '{label}' is at least {min_length} s long")
    why = ""
    if mode == "ask":
        why = "title_mode = ask"
    elif len(live) > 1:
        ordered = [c for c in live if c.in_order]
        distinct_ordered = {c.title.segment_map for c in ordered}
        if live[0].score - live[1].score < CLOSE_SCORES:
            why = f"top scores are close ({live[0].score:.0f} vs {live[1].score:.0f})"
        elif len(distinct_ordered) > 1:
            why = f"{len(distinct_ordered)} different in-order candidates (several cuts?)"
    if not why:
        best = live[0]
        log.info("Picked title %d (%s): %s", best.title.id, best.title.source_file, ", ".join(best.reasons))
        return Pick([best.title], "score", candidates=cands)

    # 4. ask me / rip all top candidates
    top = [c for c in live if live[0].score - c.score < CLOSE_SCORES] if mode != "ask" else live
    if mode == "ask":
        top = cands
    ids = ask(top, why) if ask else None
    if ids:
        return Pick([t for t in info.titles if t.id in ids], "ask", candidates=cands)
    if mode == "ask":
        raise TitlePickError("title_mode = 'ask' needs an interactive terminal (or the GUI)")
    log.warning("Can't decide which title is the movie (%s): ripping %d candidates: %s", why, len(top),
                ", ".join(f"{c.title.id} ({c.title.source_file})" for c in top))
    return Pick([c.title for c in top], "ambiguous", flagged=why, candidates=cands)


CUT_OVERLAP = 0.6           # titles sharing this much of their pieces are cuts of one film, not two films


def cut_notes(cands: list[Candidate]) -> dict[int, str]:
    """{title id: note} for titles that are cuts of one film (seamless branching: they share most of
    their pieces and differ in length): "same film as title 3, 12 min longer". {} when none are."""
    live = [c for c in cands if not c.skip and c.title.segments]
    notes: dict[int, str] = {}
    for c in live:
        for o in live:
            if o is c:
                continue
            overlap = segment_overlap(c.title, o.title)
            diff = (c.title.duration or 0) - (o.title.duration or 0)
            if overlap is None or overlap < CUT_OVERLAP or abs(diff) < 60:
                continue
            note = (f"same film as title {o.title.id}, {abs(diff) // 60} min "
                    f"{'longer: a longer cut' if diff > 0 else 'shorter: probably the theatrical cut'}")
            notes.setdefault(c.title.id, note)
    return notes


def is_label_name(name: str, label: str) -> bool:
    """Is `name` only the disc label read as a name ('Jd Mtm Euro' or 'Jd Mtm' for 'JD_MTM_EURO'),
    not a real one? Spacing, case and the label's noise (regions, disc numbers) don't count."""
    from discrip.imdb import key
    from discrip.naming import clean_label
    return bool(name) and key(name) in {key(label), key(clean_label(label))}


def remember(known: KnownDiscs, content_hash: str | None, label: str, pick: Pick, name: str, year) -> None:
    """Save a decision that a human (or TheDiscDB) made, so this disc never needs deciding again."""
    known.put(content_hash, label, {
        "name": name, "year": year, "source": pick.source,
        "titles": [{"source_file": t.source_file, "duration": t.duration} for t in pick.titles],
        "films": [{"source_file": f.title.source_file, "duration": f.title.duration, "name": f.name, "year": f.year}
                  for f in pick.films if f.name],
    })
