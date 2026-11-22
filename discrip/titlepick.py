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


def duplicates(titles: list[Title]) -> dict[int, int]:
    """{duplicate id: id it duplicates} for titles with identical segment maps (keep lowest id)."""
    seen: dict[str, int] = {}
    dup: dict[int, int] = {}
    for t in sorted(titles, key=lambda t: t.id):
        key = t.segment_map
        if not key or len(t.segments) < 2:
            continue
        if key in seen:
            dup[t.id] = seen[key]
        else:
            seen[key] = t.id
    return dup


# --------------------------------------------------------------------------- candidates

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
    return out


def score_titles(info: DiscInfo, langs: LanguagesConfig, min_length: int,
                 db_map: dict[int, DbTitle] | None = None) -> list[Candidate]:
    """All titles >= min_length, scored; skipped ones (play-all, duplicates, outside the 3%
    window) are included with .skip set so the table can show why."""
    db_map = db_map or {}
    long_titles = [t for t in info.titles if t.duration >= min_length]
    play_all = find_play_all(info.titles)
    dups = duplicates(long_titles)
    pool = [t for t in long_titles if t.id not in play_all and t.id not in dups]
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
        elif t.duration < longest * (1 - CANDIDATE_WINDOW):
            c.skip = "shorter than main candidates"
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
class Pick:
    titles: list[Title]
    source: str                       # override | known | thediscdb | score | ask | ambiguous
    name: str = ""                    # movie name if known (TheDiscDB / known_discs)
    year: int | None = None
    flagged: str = ""                 # set when we ripped several because we couldn't decide
    candidates: list[Candidate] = field(default_factory=list)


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
            if chosen and len(chosen) == len(entry.get("titles", [])):
                log.info("Known disc: using saved choice %s", ", ".join(t.source_file for t in chosen))
                return Pick(chosen, "known", entry.get("name", ""), entry.get("year"), candidates=cands)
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


def remember(known: KnownDiscs, content_hash: str | None, label: str, pick: Pick, name: str, year) -> None:
    """Save a decision that a human (or TheDiscDB) made, so this disc never needs deciding again."""
    known.put(content_hash, label, {
        "name": name, "year": year, "source": pick.source,
        "titles": [{"source_file": t.source_file, "duration": t.duration} for t in pick.titles],
    })
