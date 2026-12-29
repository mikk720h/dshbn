"""TheDiscDB (thediscdb.com) lookups: which title on a disc is the main movie, plus name + year.

Flow for a ContentHash (see discid.py):
  1. cache/thediscdb/<hash>.json              (results, including "not in the database")
  2. GraphQL identify query                   -> media title/year + release slug + disc index
  3. that disc's JSON from the data repo      -> titles (source playlist, duration, item type)
     (falls back to a GraphQL titles query if the file can't be located)
  4. API down: search the data repo's file tree (cached, refreshed at most daily) for folders
     matching the disc label, fetch only those disc files and compare their ContentHash.

Politeness: User-Agent "DiscRip/1.0", one request per step, no retry loops, results cached.
Live measurements (Nov 2026): identify takes 0.5 s for an unknown hash but up to ~20 s for a
match, and the GraphQL titles query ~30 s, so timeouts are longer than the 10 s first planned.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from discrip.logsetup import log
from discrip.robot import parse_duration

API_URL = "https://thediscdb.com/graphql"
TREE_URL = "https://api.github.com/repos/TheDiscDb/data/git/trees/main?recursive=1"
RAW_URL = "https://raw.githubusercontent.com/TheDiscDb/data/main/"
USER_AGENT = "DiscRip/1.0"
IDENTIFY_TIMEOUT = 30
TITLES_TIMEOUT = 60
FETCH_TIMEOUT = 15
TREE_MAX_AGE = 24 * 3600
NEGATIVE_MAX_AGE = 7 * 24 * 3600   # re-ask about unknown discs after a week
MAX_FALLBACK_FILES = 12
CACHE_VERSION = 4          # 2: episode ranges, release slug, disc number; 3: number of discs in the release;
                           # 4: chapters, and the release that has the disc's languages

IDENTIFY_QUERY = """query Identify($h: String!) {
  mediaItems(first: 5, where: { releases: { some: { discs: { some: { contentHash: { eq: $h } } } } } }) {
    nodes { title year type slug releases { slug title year locale discs { index slug name format contentHash } } }
  }
}"""

TITLES_QUERY = """query Titles($h: String!) {
  mediaItems(first: 1, where: { releases: { some: { discs: { some: { contentHash: { eq: $h } } } } } }) {
    nodes { releases { slug discs { contentHash titles { index sourceFile duration size item { title type season episode } } } } }
  }
}"""


# A release by the barcode on its case (TheDiscDB keeps each release's UPC, as in its release.json "Upc").
BARCODE_QUERY = """query Barcode($u: String!) {
  mediaItems(first: 3, where: { releases: { some: { upc: { eq: $u } } } }) {
    nodes { title year type releases { slug title year upc discs { index name } } }
  }
}"""


def barcode_digits(text: str) -> str:
    """'0 24543 71119 3' -> '024543711193'; '' when it isn't a barcode (8, 12 or 13 digits)."""
    digits = re.sub(r"[\s\-]", "", text or "")
    return digits if digits.isdigit() and len(digits) in (8, 12, 13) else ""


def barcode_forms(digits: str) -> list[str]:
    """The ways one barcode is written: a UPC-A of 12 digits is the EAN-13 with a 0 in front."""
    forms = [digits]
    if len(digits) == 13 and digits.startswith("0"):
        forms.append(digits[1:])
    elif len(digits) == 12:
        forms.append("0" + digits)
    return forms


@dataclass
class BarcodeHit:
    title: str
    year: int | None
    type: str                    # movie | series
    release: str = ""            # "2013 Blu-ray"
    discs: int = 0


class LookupError_(Exception):
    """Network/API failure (as opposed to 'not in the database')."""


Fetcher = Callable[[str, bytes | None, dict, float], bytes]


def _urllib_fetch(url: str, data: bytes | None, headers: dict, timeout: float) -> bytes:
    if data is None and url.startswith(TMDB_CACHED):
        return _tmdb_cached(url, headers, timeout)
    return _download(url, data, headers, timeout)


def _download(url: str, data: bytes | None, headers: dict, timeout: float) -> bytes:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


# TMDB's answers are kept on disk for a few days: a disc looked up again (a re-rip, the next disc of a
# box set, Wrong film?) asks TMDB nothing, and when TMDB can't be reached an older answer is used.
TMDB_CACHED = "https://api.themoviedb.org/3/"
TMDB_FRESH_DAYS = 3
TMDB_KEEP_DAYS = 60
TMDB_SETTLED_DAYS = 30      # a season whose episodes have all been shown for two months doesn't change any more
_tmdb_pruned = False


def tmdb_cache_dir() -> Path:
    from discrip.config import user_config_dir
    return user_config_dir() / "cache" / "tmdb"


def _tmdb_cache_file(url: str) -> Path:
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query) if k != "api_key"]   # same answer either key
    key = parts.path + "?" + urllib.parse.urlencode(sorted(query))
    return tmdb_cache_dir() / (hashlib.sha1(key.encode("utf-8")).hexdigest() + ".json")


def _settled(body: bytes) -> bool:
    """An episode list whose every episode was shown over 60 days ago."""
    try:
        data = json.loads(body)
        eps = data.get("episodes") or [e for g in data.get("groups") or [] for e in g.get("episodes") or []]
        dates = [e.get("air_date") or "" for e in eps]
    except (ValueError, AttributeError):
        return False
    return bool(dates) and all(dates) and max(dates) < time.strftime("%Y-%m-%d", time.localtime(time.time() - 60 * 86400))


def _tmdb_cached(url: str, headers: dict, timeout: float) -> bytes:
    global _tmdb_pruned
    path = _tmdb_cache_file(url)
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        age = None
    if age is not None and age < TMDB_SETTLED_DAYS * 86400:
        try:
            body = path.read_bytes()
            if age < TMDB_FRESH_DAYS * 86400 or _settled(body):
                return body
        except OSError:
            pass
    try:
        body = _download(url, None, headers, timeout)
    except Exception as exc:
        if age is not None:                            # TMDB is away: an older answer beats none
            try:
                old = path.read_bytes()
                log.info("TMDB can't be reached (%s); using its answer from %.0f day(s) ago", exc, age / 86400)
                return old
            except OSError:
                pass
        raise
    try:
        json.loads(body)                               # only whole answers are kept
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(body)
        os.replace(tmp, path)
        if not _tmdb_pruned:
            _tmdb_pruned = True
            for old in path.parent.glob("*.json"):
                if time.time() - old.stat().st_mtime > TMDB_KEEP_DAYS * 86400:
                    old.unlink(missing_ok=True)
    except (OSError, ValueError) as exc:
        log.debug("TMDB answer not kept: %s", exc)
    return body


# --------------------------------------------------------------------------- data

@dataclass
class DbTitle:
    index: int
    source_file: str          # e.g. "00800.mpls" - matches makemkvcon TINFO attribute 16
    duration: int             # seconds
    size: int
    item_title: str = ""      # e.g. "Alien Director's Cut"
    item_type: str = ""       # MainMovie | Extra | Episode | Other | ...
    segment_map: str = ""
    season: int | None = None   # series discs
    episode: int | None = None
    episode_last: int | None = None   # a title holding several episodes: "8-14" -> episode 8, last 14
    chapters: int = 0           # 0 = TheDiscDB doesn't list them (it does for about half its discs)

    @property
    def episode_count(self) -> int:
        if self.episode is not None and self.episode_last is not None and self.episode_last >= self.episode:
            return self.episode_last - self.episode + 1
        return 1

    def episode_names(self) -> list[str]:
        """One name per episode for a title holding several, split on " / " or ", " but only when
        that gives exactly the right number (episode names may contain commas themselves)."""
        n = self.episode_count
        if n < 2:
            return [self.item_title] if self.item_title else []
        for sep in (" / ", ", "):
            names = [x.strip() for x in self.item_title.split(sep)]
            if len(names) == n and all(names):
                return names
        return []


@dataclass
class DbDisc:
    content_hash: str
    media_title: str
    year: int | None
    media_type: str = ""      # Movie | Series
    release: str = ""
    disc_name: str = ""
    disc_format: str = ""
    titles: list[DbTitle] = field(default_factory=list)
    source: str = "api"       # api | repo | cache
    release_slug: str = ""    # where the release lives in TheDiscDB's data (for its other discs)
    disc_index: int = 0       # 1 = first disc of the release
    disc_count: int = 0       # discs in the release (0 = unknown)
    episodes_before: int | None = None   # episodes of this season on the release's earlier discs

    @property
    def season(self) -> int:
        """The season most of this disc's episodes belong to (1 when TheDiscDB doesn't say)."""
        from collections import Counter
        seasons = Counter(t.season for t in self.titles if t.item_type.lower() == "episode" and t.season)
        return seasons.most_common(1)[0][0] if seasons else 1

    @property
    def main_features(self) -> list[DbTitle]:
        return [t for t in self.titles if t.item_type.lower() == "mainmovie"]

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict) -> "DbDisc":
        d = dict(d)
        d["titles"] = [DbTitle(**t) for t in d.get("titles", [])]
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})


def parse_repo_disc(data: dict) -> list[DbTitle]:
    """Titles from a data-repo discNN.json (PascalCase keys)."""
    out = []
    for t in data.get("Titles", []):
        item = t.get("Item") or {}
        out.append(DbTitle(
            index=int(t.get("Index", 0)),
            source_file=t.get("SourceFile", "") or "",
            duration=parse_duration(t.get("Duration", "") or ""),
            size=int(t.get("Size") or 0),
            item_title=item.get("Title", "") or "",
            item_type=item.get("Type", "") or "",
            segment_map=t.get("SegmentMap", "") or "",
            season=_opt_int(item.get("Season")),
            episode=_episode_range(item.get("Episode"))[0],
            episode_last=_episode_range(item.get("Episode"))[1],
            chapters=len(item.get("Chapters") or []),
        ))
    return out


def parse_api_titles(titles: list[dict]) -> list[DbTitle]:
    out = []
    for t in titles:
        item = t.get("item") or {}
        out.append(DbTitle(
            index=int(t.get("index") or 0),
            source_file=t.get("sourceFile") or "",
            duration=parse_duration(t.get("duration") or ""),
            size=int(t.get("size") or 0),
            item_title=item.get("title") or "",
            item_type=item.get("type") or "",
            segment_map=t.get("segmentMap") or "",
            season=_opt_int(item.get("season") or t.get("season")),
            episode=_episode_range(item.get("episode") or t.get("episode"))[0],
            episode_last=_episode_range(item.get("episode") or t.get("episode"))[1],
        ))
    return out


def _episode_range(v) -> tuple[int | None, int | None]:
    """'8' -> (8, None); '8-14' -> (8, 14); anything else -> (None, None)."""
    m = re.fullmatch(r"\s*(\d+)\s*(?:[-–]\s*(\d+)\s*)?", str(v)) if v not in (None, "") else None
    if not m:
        return None, None
    return int(m.group(1)), (int(m.group(2)) if m.group(2) else None)


def _after_disc(titles: list[DbTitle], season: int, before: int) -> int:
    """Last episode number of `season` after one more disc: its highest numbered episode when
    TheDiscDB numbers them, else `before` plus the episodes on it (several names joined by " / " in
    one title count separately; the same name twice counts once)."""
    eps = [t for t in titles if t.item_type.lower() == "episode" and (t.season or season) == season]
    numbers = [t.episode_last or t.episode for t in eps if t.episode]
    if numbers:
        return max(before, max(numbers))
    names: set[str] = set()
    unnamed = 0
    for t in eps:
        parts = [n.strip().lower() for n in t.item_title.split(" / ") if n.strip()]
        if parts:
            names.update(parts)
        else:
            unnamed += 1
    return before + len(names) + unnamed


def _opt_int(v) -> int | None:
    try:
        return int(str(v).strip()) if v not in (None, "") else None
    except ValueError:
        return None


_LANG2 = {"eng": "en", "dan": "da", "swe": "sv", "nor": "no", "nob": "no", "fin": "fi", "ger": "de", "deu": "de",
          "fre": "fr", "fra": "fr", "spa": "es", "ita": "it", "dut": "nl", "nld": "nl", "jpn": "ja", "por": "pt",
          "pol": "pl", "rus": "ru", "cze": "cs", "ces": "cs", "hun": "hu", "tur": "tr", "tha": "th", "kor": "ko",
          "chi": "zh", "zho": "zh", "gre": "el", "ell": "el", "ice": "is", "isl": "is"}


def _lang2(code: str) -> str:
    """'eng' / 'en-US' -> 'en'; a language without a short code here stays as it is."""
    c = (code or "").lower().split("-")[0]
    return _LANG2.get(c, c)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"^(the|a|an)\s+", "", re.sub(r"[^a-z0-9]+", " ", s).strip())
    return s.replace(" ", "")


# --------------------------------------------------------------------------- client

class TheDiscDB:
    def __init__(self, cache_dir: Path, api_key: str = "", api_key_header: str = "X-API-Key",
                 fetch: Fetcher | None = None, now: Callable[[], float] = time.time):
        self.cache_dir = Path(cache_dir)
        self.api_key = api_key
        self.api_key_header = api_key_header
        self._fetch = fetch or _urllib_fetch
        self.now = now

    # -- http
    def _headers(self, json_body: bool = False) -> dict:
        h = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if json_body:
            h["Content-Type"] = "application/json"
        return h

    def _get(self, url: str, timeout: float = FETCH_TIMEOUT) -> bytes:
        try:
            return self._fetch(url, None, self._headers(), timeout)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LookupError_(f"{urllib.parse.urlsplit(url).netloc}: {exc}") from exc

    def _graphql(self, query: str, variables: dict, timeout: float) -> dict:
        headers = self._headers(json_body=True)
        if self.api_key:
            headers[self.api_key_header] = self.api_key
        body = json.dumps({"query": query, "variables": variables}).encode()
        try:
            raw = self._fetch(API_URL, body, headers, timeout)
            data = json.loads(raw)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise LookupError_(f"TheDiscDB API: {exc}") from exc
        if data.get("errors"):
            raise LookupError_(f"TheDiscDB API error: {data['errors'][0].get('message', data['errors'])}")
        return data.get("data") or {}

    # -- cache
    def _cache_file(self, content_hash: str) -> Path:
        return self.cache_dir / f"{content_hash}.json"

    def _read_cache(self, content_hash: str) -> tuple[bool, DbDisc | None]:
        p = self._cache_file(content_hash)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False, None
        if data.get("found") and data.get("v", 1) < CACHE_VERSION:
            return False, None                   # saved by an older DiscRip that missed some fields
        if data.get("found"):
            disc = DbDisc.from_json(data["disc"])
            disc.source = "cache"
            return True, disc
        if self.now() - data.get("checked", 0) < NEGATIVE_MAX_AGE:
            return True, None
        return False, None

    def _write_cache(self, content_hash: str, disc: DbDisc | None) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        payload = {"found": disc is not None, "checked": int(self.now()), "v": CACHE_VERSION}
        if disc:
            payload["disc"] = disc.to_json()
        self._cache_file(content_hash).write_text(json.dumps(payload, indent=1), encoding="utf-8")

    # -- public
    def lookup(self, content_hash: str, label: str = "", audio=()) -> DbDisc | None:
        """Return the disc, or None if TheDiscDB doesn't know it / can't be reached. `audio`: the languages
        the disc has sound in (ISO 639-2), to pick the right one when several releases hold this disc."""
        content_hash = content_hash.upper()
        hit, disc = self._read_cache(content_hash)
        if hit:
            log.debug("TheDiscDB: cached result for %s", content_hash)
            return disc
        try:
            disc = self._lookup_api(content_hash, audio)
        except LookupError_ as exc:
            log.warning("TheDiscDB API unavailable (%s); trying the data repository", exc)
            try:
                disc = self._lookup_repo_by_label(content_hash, label)
            except LookupError_ as exc2:
                log.warning("TheDiscDB data repository unavailable too (%s)", exc2)
                return None  # don't cache: it was a network problem, not an answer
            if disc is None:
                return None  # label search can miss; don't record "unknown" from it
        self._write_cache(content_hash, disc)
        return disc

    def lookup_barcode(self, barcode: str) -> BarcodeHit | None:
        """The film or show of a release, by the barcode on its case; None when TheDiscDB doesn't know it.
        Raises LookupError_ when TheDiscDB can't be reached. Answers are kept (unknown ones for a week)."""
        digits = barcode_digits(barcode)
        if not digits:
            return None
        cache = self.cache_dir / f"barcode-{digits}.json"
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if data.get("hit") or self.now() - data.get("checked", 0) < NEGATIVE_MAX_AGE:
                return BarcodeHit(**data["hit"]) if data.get("hit") else None
        except (OSError, ValueError, TypeError, KeyError):
            pass
        hit = None
        for form in barcode_forms(digits):
            nodes = (self._graphql(BARCODE_QUERY, {"u": form}, IDENTIFY_TIMEOUT).get("mediaItems") or {}).get("nodes") or []
            for node in nodes:
                release = next((r for r in node.get("releases") or [] if str(r.get("upc") or "") == form), None)
                hit = BarcodeHit(title=node.get("title") or "", year=_opt_int(node.get("year")),
                                 type=str(node.get("type") or "").lower(),
                                 release=" ".join(str(x) for x in ((release or {}).get("year"),
                                                                   (release or {}).get("title")) if x),
                                 discs=len((release or {}).get("discs") or []))
                break
            if hit:
                break
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"hit": asdict(hit) if hit else None, "checked": int(self.now())}),
                         encoding="utf-8")
        if hit:
            log.info("Barcode %s: %s (%s), %s, %d disc(s) [TheDiscDB]", digits, hit.title, hit.year,
                     hit.release or "release", hit.discs)
        else:
            log.info("Barcode %s isn't in TheDiscDB", digits)
        return hit

    def episodes_before(self, disc: DbDisc) -> int | None:
        """How many episodes of this disc's season are on the release's earlier discs, from
        TheDiscDB's data (disc 2 of a box set whose disc 1 holds 7 episodes -> 7). None when it
        can't be told (not a series, an earlier disc missing from the data, network down)."""
        if disc.media_type.lower() != "series":
            return None
        if disc.episodes_before is not None:
            return disc.episodes_before
        if not disc.release_slug or not disc.disc_index:          # cached before DiscRip kept these
            try:
                fresh = self._lookup_api(disc.content_hash)
            except LookupError_ as exc:
                log.info("TheDiscDB: can't tell which disc of the set this is (%s)", exc)
                return None
            if not fresh or not fresh.release_slug or not fresh.disc_index:
                return None
            disc.release_slug, disc.disc_index = fresh.release_slug, fresh.disc_index
        season, total = disc.season, 0
        folder = f"data/series/{disc.media_title} ({disc.year})/{disc.release_slug}"
        for n in range(1, disc.disc_index):
            try:
                data = json.loads(self._get(RAW_URL + urllib.parse.quote(f"{folder}/disc{n:02d}.json")))
            except (LookupError_, ValueError) as exc:
                log.info("TheDiscDB: disc %d of %s isn't available (%s); episode numbers not set from it",
                         n, disc.release, exc)
                return None
            total = _after_disc(parse_repo_disc(data), season, total)
        disc.episodes_before = total
        self._write_cache(disc.content_hash, disc)
        return total

    MAX_RELEASES = 5                # the same disc in more releases than this: the first ones are compared

    def _lookup_api(self, content_hash: str, audio=()) -> DbDisc | None:
        data = self._graphql(IDENTIFY_QUERY, {"h": content_hash}, IDENTIFY_TIMEOUT)
        nodes = (data.get("mediaItems") or {}).get("nodes") or []
        found: list[tuple[DbDisc, str]] = []                    # (disc, the release's locale)
        for media in nodes:
            for rel in media.get("releases") or []:
                for d in rel.get("discs") or []:
                    if (d.get("contentHash") or "").upper() != content_hash:
                        continue
                    disc = DbDisc(content_hash=content_hash, media_title=media.get("title") or "",
                                  year=media.get("year"), media_type=media.get("type") or "",
                                  release=rel.get("title") or "", disc_name=d.get("name") or "",
                                  disc_format=d.get("format") or "", source="api",
                                  release_slug=rel.get("slug") or "", disc_index=int(d.get("index") or 0),
                                  disc_count=len(rel.get("discs") or []))
                    found.append((disc, str(rel.get("locale") or "").lower()))
                    break
        if not found:
            return None
        disc = found[0][0]
        if len(found) > 1:
            disc = self._best_release(found[:self.MAX_RELEASES], audio)
        if not disc.titles:
            disc.titles = self._titles_for(disc, disc.release_slug, disc.disc_index or 1)
        return disc

    def _best_release(self, found: list[tuple[DbDisc, str]], audio) -> DbDisc:
        """The same disc is sold in several releases: the one listed with the sound this disc has, then one
        sold in a country of those languages, then TheDiscDB's first."""
        want = {_lang2(a) for a in audio if a}
        if not want:
            return found[0][0]

        def score(item):
            disc, locale = item
            langs: set[str] = set()
            disc.titles = self._titles_for(disc, disc.release_slug, disc.disc_index or 1, langs, repo_only=True)
            alike = len(want & langs) / len(want | langs) if langs else 0.0
            return round(alike, 3), locale[:2] in want - {"en"}, bool(disc.titles)
        scores = [score(f) for f in found]
        best = max(range(len(found)), key=lambda i: (scores[i], -i))
        log.info("TheDiscDB has this disc in %d releases (%s): %s fits its languages best", len(found),
                 "; ".join(d.release or d.release_slug for d, _ in found), found[best][0].release or "the first")
        return found[best][0]

    def _titles_for(self, disc: DbDisc, release_slug: str, disc_index: int, langs: set[str] | None = None,
                    repo_only: bool = False) -> list[DbTitle]:
        """The disc's titles; the languages of their sound are added to `langs`."""
        kind = "series" if disc.media_type.lower() == "series" else "movie"
        folder = f"data/{kind}/{disc.media_title} ({disc.year})/{release_slug}"
        url = RAW_URL + urllib.parse.quote(f"{folder}/disc{disc_index:02d}.json")
        try:
            data = json.loads(self._get(url))
            if (data.get("ContentHash") or "").upper() == disc.content_hash:
                if langs is not None:
                    langs.update(_lang2(tr.get("LanguageCode")) for t in data.get("Titles") or []
                                 for tr in t.get("Tracks") or [] if tr.get("Type") == "Audio" and tr.get("LanguageCode"))
                return parse_repo_disc(data)
            log.debug("TheDiscDB: %s has a different ContentHash", url)
        except (LookupError_, ValueError) as exc:
            log.debug("TheDiscDB: disc file %s not usable: %s", url, exc)
        if repo_only:
            return []
        data = self._graphql(TITLES_QUERY, {"h": disc.content_hash}, TITLES_TIMEOUT)
        for media in (data.get("mediaItems") or {}).get("nodes") or []:
            for rel in media.get("releases") or []:
                for d in rel.get("discs") or []:
                    if (d.get("contentHash") or "").upper() == disc.content_hash:
                        return parse_api_titles(d.get("titles") or [])
        return []

    # -- a show's episode lengths, from any of its releases
    SHOW_FILES = 24                 # at most this many disc files are fetched for one show
    SHOW_MAX_AGE = 7 * 24 * 3600

    def show_episode_lengths(self, show: str, year: int | None = None) -> dict:
        """{(season, episode): [lengths in seconds]} from every release of `show` in TheDiscDB's data,
        also when the disc in the drive isn't there itself (another region, another box). Cached for
        a week; {} when the show isn't there or the data can't be reached."""
        key = _norm(show)
        if not key:
            return {}
        p = self.cache_dir / f"_show-{key}-{year or ''}.json"
        try:
            cached = json.loads(p.read_text(encoding="utf-8"))
            if self.now() - cached.get("fetched", 0) < self.SHOW_MAX_AGE:
                return {(int(s), int(e)): v for s, e, v in cached["episodes"]}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        out: dict = {}
        try:
            paths = self._tree()
        except (LookupError_, ValueError) as exc:
            log.info("TheDiscDB: the show list can't be read (%s)", exc)
            return {}
        files = []
        for path in paths:
            m = re.match(r"^data/series/(.+) \((\d{4})\)/([^/]+)/disc(\d+)\.json$", path)
            if m and _norm(m.group(1)) == key and (not year or abs(int(m.group(2)) - year) <= 1):
                files.append(path)
        for path in files[:self.SHOW_FILES]:
            try:
                data = json.loads(self._get(RAW_URL + urllib.parse.quote(path)))
            except (LookupError_, ValueError):
                continue
            for t in parse_repo_disc(data):
                if t.item_type.lower() == "episode" and t.season and t.episode and t.duration \
                        and t.episode_count == 1:
                    lengths = out.setdefault((t.season, t.episode), [])
                    if t.duration not in lengths:
                        lengths.append(t.duration)
        if files:
            log.info("TheDiscDB: episode lengths of %s from %d disc file(s): %d episodes", show,
                     min(len(files), self.SHOW_FILES), len(out))
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"fetched": int(self.now()),
                                     "episodes": [[s, e, v] for (s, e), v in sorted(out.items())]}), encoding="utf-8")
        except OSError:
            pass
        return out


    # -- data-repo fallback
    def _tree(self) -> list[str]:
        """Paths of every discNN.json in the data repo; cached, refreshed at most daily."""
        p = self.cache_dir / "_repo-tree.json"
        try:
            cached = json.loads(p.read_text(encoding="utf-8"))
            if self.now() - cached.get("fetched", 0) < TREE_MAX_AGE:
                return cached["paths"]
        except (OSError, ValueError, KeyError):
            cached = None
        try:
            data = json.loads(self._get(TREE_URL, timeout=30))
        except (LookupError_, ValueError):
            if cached:
                return cached["paths"]  # stale is better than nothing
            raise
        paths = [e["path"] for e in data.get("tree", [])
                 if e.get("type") == "blob" and re.search(r"/disc\d+\.json$", e["path"])]
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"fetched": int(self.now()), "paths": paths}), encoding="utf-8")
        return paths

    def _lookup_repo_by_label(self, content_hash: str, label: str) -> DbDisc | None:
        from discrip.naming import clean_label  # local import: naming imports nothing from here
        from discrip.imdb import other_numbers
        name = clean_label(label) if label else ""
        want = {_norm(n) for n in (name, *other_numbers(name))} - {""}      # 'Rocky 2' is Rocky II
        if not want:
            return None
        candidates = []
        for path in self._tree():
            m = re.match(r"^data/(movie|series)/(.+) \((\d{4})\)/([^/]+)/disc(\d+)\.json$", path)
            if m and _norm(m.group(2)) in want:
                candidates.append((path, m))
        for path, m in candidates[:MAX_FALLBACK_FILES]:
            try:
                data = json.loads(self._get(RAW_URL + urllib.parse.quote(path)))
            except (LookupError_, ValueError):
                continue
            if (data.get("ContentHash") or "").upper() == content_hash:
                return DbDisc(content_hash=content_hash, media_title=m.group(2), year=int(m.group(3)),
                              media_type="Series" if m.group(1) == "series" else "Movie",
                              release=m.group(4), disc_name=data.get("Name") or "",
                              disc_format=data.get("Format") or "", titles=parse_repo_disc(data), source="repo",
                              release_slug=m.group(4), disc_index=int(m.group(5)))
        return None
