"""IMDb's own data files as a last-resort name lookup (when TheDiscDB and TMDB know nothing).

IMDb has no free API; it publishes data files for personal, non-commercial use
(https://developer.imdb.com/non-commercial-datasets/). Two of them, title.basics and
title.ratings (about 250 MB together), are streamed into a small local index once and
refreshed at most once a week, in the background. A lookup never waits for a download: until
the index exists, IMDb simply has no answer.
"""

from __future__ import annotations

import gzip
import io
import os
import re
import sqlite3
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from discrip.logsetup import log

DATASETS = "https://datasets.imdbws.com"
USER_AGENT = "DiscRip/1.0"
REFRESH_DAYS = 7
# a stand-up show or concert on DVD is often a "tvSpecial" or a "video" on IMDb (Jeff Dunham: Minding
# the Monsters): kept as films, so a disc of one can be named too
KINDS = {"movie": "movie", "tvMovie": "movie", "tvSpecial": "movie", "video": "movie",
         "tvSeries": "tv", "tvMiniSeries": "tv"}
INDEX_VERSION = 2               # 2: TV specials and videos too (an older index is built again)

_building = threading.Lock()


@dataclass
class ImdbTitle:
    imdb_id: str
    kind: str                 # movie | tv
    title: str
    year: int | None
    minutes: int | None
    votes: int


def key(text: str) -> str:
    """'The End of Evangelion' / 'THE_END_OF_EVANGELION' -> 'theendofevangelion'."""
    return re.sub(r"[\W_]+", "", (text or "").lower())


def keys(title: str) -> list[str]:
    """A title's search keys: whole, and the part after a colon ('Neon Genesis Evangelion: The End
    of Evangelion' is found as 'The End of Evangelion' too; 'DC Showcase - Batman: Death in the
    Family' as 'Batman: Death in the Family')."""
    out = [key(title)]
    if ":" in (title or ""):
        out.append(key(title.rsplit(":", 1)[1]))
    if " - " in (title or ""):                  # 'DC Showcase - Batman: Death in the Family'
        out.append(key(title.split(" - ", 1)[1]))
    return [k for k in dict.fromkeys(out) if k]


_ROMAN = ("I II III IV V VI VII VIII IX X XI XII XIII XIV XV XVI XVII XVIII XIX XX").split()
_WORDS = ("One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen "
          "Seventeen Eighteen Nineteen Twenty").split()
_NUMBER_OF = {**{str(n): n for n in range(1, 21)}, **{w.lower(): n for n, w in enumerate(_WORDS, 1)}}
_ROMAN_OF = {r.lower(): n for n, r in enumerate(_ROMAN, 1)}
_COUNTED = {"part", "vol", "volume", "chapter", "episode", "book"}      # 'Part I' is a number; 'I, Robot' isn't


def other_numbers(title: str, limit: int = 8) -> list[str]:
    """The title with its number written the other ways: 'Rocky 2' -> ['Rocky II', 'Rocky Two'],
    'TWELVE MONKEYS' -> ['12 MONKEYS']. [] when it has no number from 1 to 20. A lone I, V or X counts
    only as the last word or after a word like 'Part' ('V for Vendetta' keeps its V), and no title
    begins with a Roman number."""
    text = re.sub(r"([^\W\d_]{3,})(\d{1,2})$", r"\1 \2", (title or "").replace("_", " ").strip())   # 'ROCKY2'
    words = [(m.start(), m.end(), m.group().lower()) for m in re.finditer(r"[^\W_]+", text)]
    out = [text]
    for i in range(len(words) - 1, -1, -1):         # last word first: the places before it stay right
        start, end, word = words[i]
        n, first = _NUMBER_OF.get(word), i == 0
        if n is None and not first and (len(word) > 1 or i == len(words) - 1 or words[i - 1][2] in _COUNTED):
            n = _ROMAN_OF.get(word)
        if n is None:
            continue
        ways = [str(n), *([] if first else [_ROMAN[n - 1]]), _WORDS[n - 1]]
        out += [t[:start] + w + t[end:] for t in out for w in ways if w.lower() != word]
    return [t for t in dict.fromkeys(out) if t != title.replace("_", " ").strip()][:limit] if title else []


def other_and(title: str) -> list[str]:
    """The title with its "and" written the other way: 'Ernest and Celestine' -> ['Ernest & Celestine'] (a disc's
    label can't hold an "&"). [] when it has neither."""
    if "&" in (title or ""):
        return [re.sub(r"\s*&\s*", " and ", title).strip()]
    out = re.sub(r"(?<=[ _])and(?=[ _])", "&", title or "", flags=re.IGNORECASE)
    return [out] if out != (title or "") else []


def same_title(a: str, b: str) -> bool:
    """The same name, however its numbers are written ('2 Broke Girls' and 'Two Broke Girls')."""
    return bool(key(a)) and key(b) in {key(a), *map(key, other_numbers(a))}


def index_path(cache_dir: Path) -> Path:
    return Path(cache_dir) / "imdb" / "titles.sqlite"


def _age_days(path: Path) -> float | None:
    try:
        return (time.time() - path.stat().st_mtime) / 86400
    except OSError:
        return None


def ensure_index(cache_dir: Path, *, background: bool = True, fetch=None) -> bool:
    """Start (or, background=False, run) a download when the index is missing or a week old.
    Returns True when an index is there to use right now (an old one counts)."""
    path = index_path(cache_dir)
    age = _age_days(path)
    if age is not None and age < REFRESH_DAYS and (not has_episodes(cache_dir)
                                                   or index_version(cache_dir) < INDEX_VERSION):
        age = REFRESH_DAYS             # made by an older DiscRip: build it again (still usable meanwhile)
    if (age is not None and age < REFRESH_DAYS) or (os.environ.get("DISCRIP_OFFLINE") and fetch is None):
        return age is not None
    if not _building.acquire(blocking=False):
        return age is not None                    # a download is already running
    if background:
        log.info("IMDb data files: %s in the background (about 250 MB, once a week); used as soon as "
                 "they are in", "downloading" if age is None else "refreshing")
        threading.Thread(target=_build_locked, args=(path, fetch), name="imdb", daemon=True).start()
        return age is not None
    _build_locked(path, fetch)
    return index_path(cache_dir).is_file()


def _build_locked(path: Path, fetch) -> None:
    try:
        build_index(path, fetch)
    except Exception as exc:  # noqa: BLE001 - IMDb is optional
        log.warning("IMDb data files could not be downloaded: %s", exc)
    finally:
        _building.release()


def _open(url: str, fetch):
    if fetch is not None:                 # tests: the file's bytes
        return io.BytesIO(fetch(url))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(req, timeout=60)


def _rows(url: str, fetch):
    with _open(url, fetch) as raw, gzip.open(raw, "rt", encoding="utf-8", newline="") as f:
        next(f, None)                       # header
        for line in f:
            yield line.rstrip("\n").split("\t")


def _int(v: str) -> int | None:
    return int(v) if v.isdigit() else None


EPISODE_SHOW_MIN_VOTES = 100      # episode titles only for shows people know (keeps the index small)
_PLACEHOLDER = re.compile(r"^Episode #?\d+(\.\d+)?$", re.I)     # IMDb's "Episode #1.5": no real title


def _tid(tconst: str) -> int | None:
    return int(tconst[2:]) if tconst[:2] == "tt" and tconst[2:].isdigit() else None


def build_index(path: Path, fetch=None) -> None:
    """Stream title.basics + title.ratings + title.episode into a fresh index next to the old one,
    then swap. Episode titles are kept for shows with EPISODE_SHOW_MIN_VOTES votes or more."""
    start = time.monotonic()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.unlink(missing_ok=True)
    for old_tmp in path.parent.glob(path.stem + ".*.tmp"):    # a download cut short (app closed)
        if time.time() - old_tmp.stat().st_mtime > 6 * 3600:
            old_tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    try:
        db.execute("CREATE TABLE titles (id TEXT PRIMARY KEY, kind TEXT, title TEXT, year INT, minutes INT, "
                   "votes INT DEFAULT 0)")
        db.execute("CREATE TABLE names (key TEXT, id TEXT)")
        db.execute("CREATE TABLE meta (version INT)")
        db.execute("INSERT INTO meta VALUES (?)", (INDEX_VERSION,))
        db.execute("CREATE TABLE episodes (show TEXT, season INT, episode INT, title TEXT, original TEXT)")
        db.execute("CREATE TEMP TABLE ep_titles (id INTEGER PRIMARY KEY, title TEXT, original TEXT)")   # gone when closed
        batch, names, eps = [], [], []

        def flush():
            db.executemany("INSERT OR IGNORE INTO titles (id, kind, title, year, minutes) VALUES (?,?,?,?,?)", batch)
            db.executemany("INSERT INTO names VALUES (?,?)", names)
            db.executemany("INSERT OR IGNORE INTO ep_titles VALUES (?,?,?)", eps)
            batch.clear(), names.clear(), eps.clear()
        for r in _rows(f"{DATASETS}/title.basics.tsv.gz", fetch):
            # tconst titleType primaryTitle originalTitle isAdult startYear endYear runtimeMinutes genres
            if len(r) < 8 or r[4] == "1":
                continue
            if r[1] == "tvEpisode":
                if not _PLACEHOLDER.match(r[2]) and (n := _tid(r[0])) is not None:
                    eps.append((n, r[2], "" if _PLACEHOLDER.match(r[3]) or r[3] == r[2] else r[3]))
            elif r[1] in KINDS:
                batch.append((r[0], KINDS[r[1]], r[2], _int(r[5]), _int(r[7])))
                names += [(k, r[0]) for k in dict.fromkeys(keys(r[2]) + keys(r[3]))]
            if len(batch) + len(eps) >= 50_000:
                flush()
        flush()
        votes = ((_int(r[2]) or 0, r[0]) for r in _rows(f"{DATASETS}/title.ratings.tsv.gz", fetch) if len(r) >= 3)
        db.executemany("UPDATE titles SET votes = ? WHERE id = ?", votes)
        shows = {r[0] for r in db.execute("SELECT id FROM titles WHERE kind = 'tv' AND votes >= ?",
                                          (EPISODE_SHOW_MIN_VOTES,))}
        db.execute("CREATE TEMP TABLE ep_list (id INTEGER, show TEXT, season INT, episode INT)")
        # tconst parentTconst seasonNumber episodeNumber
        wanted = ((n, r[1], _int(r[2]), _int(r[3])) for r in _rows(f"{DATASETS}/title.episode.tsv.gz", fetch)
                  if len(r) >= 4 and r[1] in shows and (n := _tid(r[0])) is not None and r[3].isdigit())
        db.executemany("INSERT INTO ep_list VALUES (?,?,?,?)", wanted)
        db.execute("INSERT INTO episodes SELECT l.show, l.season, l.episode, t.title, t.original FROM ep_list l "
                   "JOIN ep_titles t ON t.id = l.id")
        db.execute("CREATE INDEX names_key ON names (key)")
        db.execute("CREATE INDEX episodes_show ON episodes (show, season)")
        count = db.execute("SELECT COUNT(*) FROM titles").fetchone()[0]
        n_eps = db.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
        db.commit()
    finally:
        db.close()
    if not count:
        tmp.unlink(missing_ok=True)
        raise ValueError("the IMDb data files held no titles")
    os.replace(tmp, path)
    log.info("IMDb data files are in: %d films and shows, %d episode titles (%.0f s)", count, n_eps,
             time.monotonic() - start)


def index_version(cache_dir: Path) -> int:
    """The index's INDEX_VERSION; 1 for one made before it was written down, 0 when unreadable."""
    try:
        db = sqlite3.connect(f"file:{index_path(cache_dir)}?mode=ro", uri=True)
        try:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'meta'").fetchone():
                return 1
            row = db.execute("SELECT version FROM meta").fetchone()
            return int(row[0]) if row else 1
        finally:
            db.close()
    except sqlite3.Error:
        return 0


def has_episodes(cache_dir: Path) -> bool:
    """An index made before episode titles were kept has no episodes table (it is rebuilt)."""
    path = index_path(cache_dir)
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            columns = [r[1] for r in db.execute("PRAGMA table_info(episodes)")]
            return "original" in columns            # older indexes: no episodes, or no original titles
        finally:
            db.close()
    except sqlite3.Error:
        return False


TITLE_STYLES = ("original", "english", "both")
_STYLE_FOR = {"imdb": "original", "imdb-english": "english", "imdb-both": "both"}


def style_for(choice: str) -> str:
    """[series] episode_titles ("imdb", "imdb-english", "imdb-both") -> a title style."""
    return _STYLE_FOR.get(choice, "original")


def episode_title(main: str, original: str, style: str = "original") -> str:
    """One episode's title in a style: "original" ("Shito, Shuurai"), "english" (IMDb's main title,
    mostly English: "Angel Attack") or "both" ("Shito, Shuurai (Angel Attack)"). Without a
    separate original title on IMDb, its main title in every style."""
    if not original or original.casefold() == main.casefold() or style == "english":
        return main
    return f"{original} ({main})" if style == "both" else original


def episode_titles(cache_dir: Path, show: str, season: int, year: int | None = None,
                   style: str = "original") -> tuple[str, dict[int, str]]:
    """(the show's name on IMDb, {episode number: title}) for one season, titles in `style`
    (episode_title). The best-known show of exactly that name (and year, give or take one, when
    known). ("", {}) when IMDb doesn't know it (or the index isn't there yet)."""
    hits = [t for t in search(cache_dir, show, "tv") if not year or not t.year or abs(t.year - year) <= 1]
    path = index_path(cache_dir)
    if not hits or not path.is_file():
        return "", {}
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            for hit in hits:                # most votes first
                rows = db.execute("SELECT episode, title, original FROM episodes WHERE show = ? AND season = ?",
                                  (hit.imdb_id, season)).fetchall()
                if rows:
                    return hit.title, {int(e): episode_title(t, o, style) for e, t, o in rows
                                       if e is not None and int(e) >= 1}   # IMDb's "episode 0": an unaired pilot
        finally:
            db.close()
    except sqlite3.Error as exc:
        log.debug("IMDb index unreadable: %s", exc)
    return "", {}


def every_episode(cache_dir: Path, show: str, year: int | None = None) -> dict[tuple[int, int], list[str]]:
    """{(season, episode): its titles} of the best-known show of that name, with episode 0 (a film between two seasons). {}
    when IMDb doesn't know it (or the index isn't there yet)."""
    for hit in search(cache_dir, show, "tv"):
        if year and hit.year and abs(hit.year - year) > 1:
            continue
        try:
            db = sqlite3.connect(f"file:{index_path(cache_dir)}?mode=ro", uri=True)
            try:
                rows = db.execute("SELECT season, episode, title, original FROM episodes WHERE show = ?", (hit.imdb_id,)).fetchall()
            finally:
                db.close()
        except sqlite3.Error as exc:
            log.debug("IMDb index unreadable: %s", exc)
            return {}
        if rows:
            return {(int(s), int(e)): [n for n in (t, o) if n] for s, e, t, o in rows if s is not None and e is not None}
    return {}


def search(cache_dir: Path, name: str, kind: str | None = None) -> list[ImdbTitle]:
    """Films/shows whose title (or original title) is exactly `name`, most voted first; [] when
    the index isn't there (yet). When there is none, `name` with its number written another way
    ('Rocky 2' is Rocky II); then a show with 'The' in front ('Tudors' is The Tudors)."""
    the = [f"The {name}"] if kind == "tv" and name and not name.lower().startswith("the ") else []
    for spelling in (name, *other_numbers(name), *the):
        found = _search(cache_dir, spelling, kind)
        if found:
            return found
    return []


def _search(cache_dir: Path, name: str, kind: str | None = None) -> list[ImdbTitle]:
    path = index_path(cache_dir)
    if not name or not path.is_file():
        return []
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            rows = db.execute("SELECT t.id, t.kind, t.title, t.year, t.minutes, t.votes FROM names n "
                              "JOIN titles t ON t.id = n.id WHERE n.key = ? ORDER BY t.votes DESC LIMIT 20",
                              (key(name),)).fetchall()
        finally:
            db.close()
    except sqlite3.Error as exc:
        log.debug("IMDb index unreadable: %s", exc)
        return []
    out = [ImdbTitle(*r) for r in dict.fromkeys(rows)]
    return [t for t in out if kind is None or t.kind == kind]


def initials(title: str) -> list[str]:
    """The first letters of a title's words, as a disc label shortens it: 'Jeff Dunham: Minding the
    Monsters' -> ['JDMTM']; also without a leading 'The'/'A' in each part ('The Lord of the Rings:
    The Fellowship of the Ring' -> ['TLOTRTFOTR', 'LOTRFOTR'])."""
    parts = [re.findall(r"[^\W_]+", re.sub(r"['’]", "", p)) for p in re.split(r"[:–—-]", title or "")]
    parts = [w for w in parts if w]
    full = "".join(w[0] for words in parts for w in words).upper()
    bare = "".join(w[0] for words in parts
                   for w in (words[1:] if len(words) > 1 and words[0].lower() in ("the", "a", "an") else words)).upper()
    return list(dict.fromkeys(x for x in (full, bare) if x))


def by_initials(cache_dir: Path, letters: str, minutes: int, slack: int = 15) -> list[ImdbTitle]:
    """Films whose title's initials are `letters` ('JDMTM') and whose length is within `slack`
    minutes of `minutes`, most voted first; [] when the index isn't there (yet)."""
    path = index_path(cache_dir)
    letters = (letters or "").upper()
    if len(letters) < 2 or not minutes or not path.is_file():
        return []
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            rows = db.execute("SELECT id, kind, title, year, minutes, votes FROM titles WHERE kind = 'movie' "
                              "AND minutes BETWEEN ? AND ? AND substr(upper(title), 1, 1) IN (?, 'T', 'A')",
                              (minutes - slack, minutes + slack, letters[0])).fetchall()
        finally:
            db.close()
    except sqlite3.Error as exc:
        log.debug("IMDb index unreadable: %s", exc)
        return []
    hits = [ImdbTitle(*r) for r in rows if letters in initials(r[2])]
    return sorted(hits, key=lambda t: -(t.votes or 0))
