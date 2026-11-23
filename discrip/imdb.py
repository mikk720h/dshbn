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
KINDS = {"movie": "movie", "tvMovie": "movie", "tvSeries": "tv", "tvMiniSeries": "tv"}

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
    of Evangelion' is found as 'The End of Evangelion' too)."""
    out = [key(title)]
    if ":" in (title or ""):
        out.append(key(title.rsplit(":", 1)[1]))
    return [k for k in dict.fromkeys(out) if k]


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


def build_index(path: Path, fetch=None) -> None:
    """Stream title.basics + title.ratings into a fresh index next to the old one, then swap."""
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
        batch, names = [], []
        for r in _rows(f"{DATASETS}/title.basics.tsv.gz", fetch):
            # tconst titleType primaryTitle originalTitle isAdult startYear endYear runtimeMinutes genres
            if len(r) < 8 or r[1] not in KINDS or r[4] == "1":
                continue
            batch.append((r[0], KINDS[r[1]], r[2], _int(r[5]), _int(r[7])))
            names += [(k, r[0]) for k in dict.fromkeys(keys(r[2]) + keys(r[3]))]
            if len(batch) >= 50_000:
                db.executemany("INSERT OR IGNORE INTO titles (id, kind, title, year, minutes) VALUES (?,?,?,?,?)", batch)
                db.executemany("INSERT INTO names VALUES (?,?)", names)
                batch, names = [], []
        db.executemany("INSERT OR IGNORE INTO titles (id, kind, title, year, minutes) VALUES (?,?,?,?,?)", batch)
        db.executemany("INSERT INTO names VALUES (?,?)", names)
        votes = ((_int(r[2]) or 0, r[0]) for r in _rows(f"{DATASETS}/title.ratings.tsv.gz", fetch) if len(r) >= 3)
        db.executemany("UPDATE titles SET votes = ? WHERE id = ?", votes)
        db.execute("CREATE INDEX names_key ON names (key)")
        count = db.execute("SELECT COUNT(*) FROM titles").fetchone()[0]
        db.commit()
    finally:
        db.close()
    if not count:
        tmp.unlink(missing_ok=True)
        raise ValueError("the IMDb data files held no titles")
    os.replace(tmp, path)
    log.info("IMDb data files are in: %d films and shows (%.0f s)", count, time.monotonic() - start)


def search(cache_dir: Path, name: str, kind: str | None = None) -> list[ImdbTitle]:
    """Films/shows whose title (or original title) is exactly `name`, most voted first; [] when
    the index isn't there (yet)."""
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
