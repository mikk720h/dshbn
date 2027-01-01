"""Danish subtitles for the films and episodes you pick: from OpenSubtitles.com, else translated.

Press "Find Danish subtitles" on the disc or on an encode, at any time. Once the file is in the library
OpenSubtitles.com is asked for them, by the film's or show's TMDB/IMDb number. A subtitle made for another
version of the film (another cut, PAL speed) is out of time with the disc, and nothing on the site says
so for a file you made yourself. So every subtitle is held up against one the disc did have (English, as a
rule): people speak at the same moments whatever the language. It is moved or stretched to fit, and one that
doesn't fit all the way through isn't used. That also catches the wrong film and the wrong episode. Its lines
then get the moments of the disc's own lines.

When none fits (or there is no key), the disc's English subtitle is translated by a machine instead
(subtranslate.py): poorer Danish, but always in time.

The subtitle is put beside the film as "Alien (1979).da.srt" (or "Alien (1979).Danish (computer translated).da.srt"),
which Jellyfin shows as Danish.
The film itself isn't touched.

OpenSubtitles.com needs DiscRip's own key from OpenSubtitles.com (Settings); a login raises how many a day may be fetched.
"""

from __future__ import annotations

import bisect
import calendar
import json
import re
import statistics
import tempfile
import threading
import time
import urllib.error
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from discrip import __version__, translator
from discrip.logsetup import log

API = "https://api.opensubtitles.com/api/v1"
PASSWORD_FILE = "opensubtitles-password.bin"
TRIES = 3                      # subtitles fetched for one file at most: each counts towards the day's limit
AGAIN = 30 * 60                # seconds before another try when the site can't be reached
AGAIN_KEY = 6 * 3600           # ... when it refuses the key or the login
DUE, ADDED, FILLED, MACHINE, NONE = "due", "added", "filled", "machine", "none"      # Job.danish
GOOD = 0.85                    # so many lines that fit, and nothing missing: the other subtitles aren't tried


class SubsError(Exception):
    """This file gets no subtitle; the text says why."""


class AlreadyThere(SubsError):
    """It has Danish subtitles: nothing to look for."""


class NotNow(Exception):
    """Nothing can be fetched right now (the day's limit, no internet): tried again after `wait` seconds."""

    def __init__(self, text: str, wait: float):
        super().__init__(text)
        self.wait = wait


class Refused(NotNow):
    """The key or the login isn't accepted: waiting won't help until the settings are right."""


# --------------------------------------------------------------------------- does it fit?

SCALES = (1.0, 25 / 23.976, 23.976 / 25, 25 / 24, 24 / 25, 24 / 23.976, 23.976 / 24)
FURTHEST = 200.0               # seconds a subtitle may be moved
NEAR = 0.5                     # a line that starts this close to one of the disc's lines hits it
ENOUGH = 0.45                  # share of the lines that must hit ...
OVER_CHANCE = 2.0              # ... and this many times more than lines put anywhere would
PART_LINES = 40                # the film is also checked piece by piece, about this many lines each
PART_ENOUGH, PART_OVER_CHANCE = 0.3, 1.4
FEWEST = 30                    # fewer lines than this can't be judged


@dataclass
class Fit:
    scale: float
    offset: float
    hits: float                # share of the lines that start with one of the disc's
    ok: bool
    why: str = ""


def _hits(times: list[float], ref: list[float]) -> list[bool]:
    out = []
    for t in times:
        i = bisect.bisect_left(ref, t - NEAR)
        out.append(i < len(ref) and ref[i] <= t + NEAR)
    return out


def _chance(ref: list[float], a: float, b: float) -> float:
    """The share of the time from a to b that is close to one of ref's lines: what random lines would hit."""
    covered, end = 0.0, a
    for r in ref[bisect.bisect_left(ref, a - NEAR):bisect.bisect_right(ref, b + NEAR)]:
        lo, hi = max(end, r - NEAR), min(b, r + NEAR)
        if hi > lo:
            covered += hi - lo
            end = hi
    return covered / (b - a) if b > a else 1.0


def _offset(times: list[float], ref: list[float]) -> tuple[int, float]:
    """(lines that agree, seconds to move) for the move most lines agree on."""
    bins: dict[int, int] = {}
    for t in times:
        for r in ref[bisect.bisect_left(ref, t - FURTHEST):bisect.bisect_right(ref, t + FURTHEST)]:
            k = int((r - t) // 0.25)
            bins[k] = bins.get(k, 0) + 1
    if not bins:
        return 0, 0.0
    # nearest to no move at all when several do equally well
    count, _, k = max((bins[k] + bins.get(k + 1, 0) + bins.get(k - 1, 0), -abs(k), k) for k in bins)
    middle = (k + 0.5) * 0.25
    near = []
    for t in times:
        i = bisect.bisect_left(ref, t + middle - NEAR)
        while i < len(ref) and ref[i] <= t + middle + NEAR:
            near.append(ref[i] - t)
            i += 1
    return count, statistics.median(near) if near else middle


def fit(lines: list[float], ref: list[float]) -> Fit:
    """How to move and stretch a subtitle whose lines start at `lines` so that it follows `ref` (the start of
    each line of a subtitle from the disc), and whether it then fits from start to end."""
    lines, ref = sorted(lines), sorted(ref)
    if len(ref) < FEWEST or len(lines) < FEWEST:
        return Fit(1.0, 0.0, 0.0, False, "too few lines to compare")
    if len(lines) < 0.3 * len(ref):
        return Fit(1.0, 0.0, 0.0, False, "only a part of the lines is in it")
    best = None
    for s in SCALES:
        count, offset = _offset([t * s for t in lines], ref)
        if best is None or count > best[0] * 1.05:            # the first (no stretch) unless another is clearly better
            best = (count, s, offset)
    _, scale, offset = best
    placed = [t * scale + offset for t in lines]
    hit = _hits(placed, ref)
    share = sum(hit) / len(hit)
    if share < max(ENOUGH, min(0.9, OVER_CHANCE * _chance(ref, placed[0], placed[-1]))):
        return Fit(scale, offset, share, False, "its lines don't come when people speak")
    parts = max(1, len(placed) // PART_LINES)
    for p in range(parts):
        a, b = p * len(placed) // parts, (p + 1) * len(placed) // parts
        got = sum(hit[a:b]) / (b - a)
        if got < max(PART_ENOUGH, min(0.8, PART_OVER_CHANCE * _chance(ref, placed[a], placed[b - 1]))):
            return Fit(scale, offset, share, False, f"it goes out of time around {int(placed[a] // 60)} min "
                                                    "(made for another version)")
    last = bisect.bisect_right(ref, placed[-1] + 60)
    if len(ref) - last > max(PART_LINES, 0.05 * len(ref)):
        return Fit(scale, offset, share, False, "it stops before the film does")
    if bisect.bisect_left(ref, placed[0] - 60) > max(PART_LINES, 0.05 * len(ref)):
        return Fit(scale, offset, share, False, "it starts long after the film does")
    return Fit(scale, offset, share, True)


# --------------------------------------------------------------------------- .srt

_TIMES = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")


def _seconds(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")[:3]) / 1000


def _clock(t: float) -> str:
    ms = max(0, round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def read_srt(text: str) -> list[tuple[float, float, str]]:
    """[(start, end, words with their <i> tags)] of an .srt."""
    out = []
    for block in re.split(r"\n\s*\n", text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")):
        m = _TIMES.search(block)
        words = block[m.end():].strip() if m else ""
        if words:
            g = m.groups()
            out.append((_seconds(*g[:4]), _seconds(*g[4:]), words))
    return sorted(out, key=lambda c: c[0])


def on_the_disc_lines(cues: list[tuple[float, float, str]], ref: list[float]) -> list[tuple[float, float, str]]:
    """Each line that comes close to one of the disc's lines starts exactly with it. A disc's line is given to the
    nearest line only, and no line changes places with its neighbour, runs into it or cuts it too short."""
    ref = sorted(ref)
    wanted: dict[int, tuple[float, int]] = {}               # disc line -> (how far off, which of cues)
    for n, (a, _, _) in enumerate(cues):
        i = bisect.bisect_left(ref, a)
        near = min((k for k in (i - 1, i) if 0 <= k < len(ref)), key=lambda k: abs(ref[k] - a), default=None)
        if near is not None and abs(ref[near] - a) <= NEAR and (near not in wanted or abs(ref[near] - a) < wanted[near][0]):
            wanted[near] = (abs(ref[near] - a), n)
    start = {n: ref[k] for k, (_, n) in wanted.items()}
    out: list[tuple[float, float, str]] = []
    for n, (a, b, w) in enumerate(cues):
        at = start.get(n, a)
        if out and (at <= out[-1][0] or (at < a and at - out[-1][0] < min(SHORTEST, a - out[-1][0]))):
            at = a                                           # the line before it would flash by
        if at >= b:
            at = a
        if out and a >= cues[n - 1][1] and out[-1][1] > at:  # they didn't overlap before
            out[-1] = (out[-1][0], max(out[-1][0] + 0.3, at - 0.04), out[-1][2])
        out.append((at, b, w))
    return out


SHORTEST = 1.0                 # seconds every line stays, when there is room ...
READ = 17                      # ... and longer for long ones: letters read in a second


def long_enough(cues: list[tuple[float, float, str]]) -> list[tuple[float, float, str]]:
    """A line that is gone before it can be read stays longer, but never into the next one."""
    out = []
    for n, (a, b, w) in enumerate(cues):
        need = min(7.0, max(SHORTEST, len(re.sub(r"<[^>]+>|\s+", " ", w).strip()) / READ))
        room = cues[n + 1][0] - 0.04 if n + 1 < len(cues) else a + need
        out.append((a, max(b, min(a + need, room)), w))
    return out


def placed(cues: list[tuple[float, float, str]], f: Fit, ref: list[float] = ()) -> list[tuple[float, float, str]]:
    moved = [(a * f.scale + f.offset, b * f.scale + f.offset, w) for a, b, w in cues]
    return long_enough([c for c in on_the_disc_lines(moved, list(ref)) if c[1] > 0])


def write_srt(cues: list[tuple[float, float, str]]) -> str:
    return "\n".join(f"{n}\n{_clock(a)} --> {_clock(b)}\n{w}\n" for n, (a, b, w) in enumerate(cues, 1))


GAP, GAP_LINES = 45.0, 6       # so long without a Danish line while the disc has this many: is talk missing?


def gaps(cues: list[tuple[float, float, str]], ref: list[float]) -> list[tuple[float, float]]:
    """The stretches where the disc has lines and the Danish has none."""
    ref, out, end = sorted(ref), [], 0.0
    for a, b in [*((c[0], c[1]) for c in cues), (max(ref, default=0.0) + 1, 0.0)]:
        if a - end >= GAP and bisect.bisect_left(ref, a - NEAR) - bisect.bisect_right(ref, end + NEAR) >= GAP_LINES:
            out.append((end, a))
        end = max(end, b)
    return out


def spoken(text: str) -> str:
    """A line without its sound descriptions and names: "[growls]" -> "", "JOHN: Hi" -> "Hi". A line marked as sung
    (♪ or #) is "" too: the owner is fine with songs that have no Danish."""
    if re.search(r"[♪♫#]", text):
        return ""
    text = re.sub(r"\[[^\]]*\]?|\([^)]*\)?|\*", " ", text)
    text = re.sub(r"(?m)^(\s*-?\s*)[A-Z][A-Z .'\d]+:", r"\1", text)
    lines = [" ".join(x.split()) for x in text.splitlines()]
    kept = [x for x in lines if len(re.findall(r"[^\W\d_]", x)) >= 2]
    if len(kept) == 1 and sum(x.startswith("-") for x in lines) > 1:
        kept[0] = kept[0].lstrip("- ")                  # the other one only made a sound
    return "\n".join(kept)


_LOST = {c: bytes([c]).decode("cp1252", "ignore") or None for c in range(0x80, 0xA0)}


def decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            pass
    else:
        text = data.decode("latin-1")
    return text.translate(_LOST)           # apostrophes and quotes someone saved with the wrong alphabet


# --------------------------------------------------------------------------- the finished file

def has_danish(mkvmerge, path: Path) -> bool:
    """A full Danish subtitle in the file, or a Danish subtitle file beside it."""
    from discrip.jobqueue import SUBTITLE_EXTS
    from discrip.subcheck import subtitle_tracks
    for p in path.parent.iterdir():
        if p.suffix.lower() in SUBTITLE_EXTS and p.name.startswith(path.stem + ".") \
                and {"da", "dan", "danish"} & set(p.name[len(path.stem):].lower().split(".")):
            return True
    return any(t.get("properties", {}).get("language") == "dan" and not t.get("properties", {}).get("forced_track")
               for t in subtitle_tracks(mkvmerge, path))


def line_starts(mkvmerge, path: Path) -> list[float]:
    """When each line of the file's own subtitle starts, in seconds: English if there is one, else the first
    with enough lines. [] when the file has none that can be read."""
    from discrip import proc, subcheck, vobsub
    from discrip.tracknames import mkvtoolnix_tool
    tracks = [t for t in subcheck.subtitle_tracks(mkvmerge, path) if not t.get("properties", {}).get("forced_track")]
    tracks.sort(key=lambda t: t.get("properties", {}).get("language") != "eng")
    for t in tracks:
        codec = (t.get("codec") or "").upper().replace(" ", "")
        with tempfile.TemporaryDirectory(prefix="discrip-danish-") as tmp:
            work = Path(tmp)
            starts: list[float] = []
            if "PGS" in codec:
                starts = [e.start for e in subcheck.parse_sup(vobsub.extract_sup(mkvmerge, path, t, work))]
            elif "VOBSUB" in codec:
                got = vobsub.extract(mkvmerge, path, t["id"], work)
                if got:
                    starts = [at for at, _ in vobsub.parse_idx(got[0].read_text(encoding="utf-8", errors="replace"))[1]]
            elif "SUBRIP" in codec or "SRT" in codec or "TEXT" in codec:
                src, tid = path, t["id"]
                if path.suffix.lower() != ".mkv":
                    src, tid = work / "subs.mkv", 0
                    proc.capture(mkvmerge.cmd("-q", "-o", src, "-D", "-A", "--no-chapters", "-s", str(t["id"]), path))
                out = work / "t.srt"
                proc.capture(mkvtoolnix_tool(mkvmerge, "mkvextract").cmd(src, "tracks", f"{tid}:{out}"))
                if out.exists():
                    starts = [a for a, _, _ in read_srt(decode(out.read_bytes()))]
        if len(starts) >= FEWEST:
            return starts
    return []


def what_to_ask(path: Path, kind: str) -> dict:
    """The search for a finished file: by the ids in its folder's name, else by its name."""
    from discrip.epcheck import episode_of
    from discrip.naming import strip_id
    if kind == "showfilm":                              # a film in a show: the folder's ids are the show's
        from discrip.retitle import parse
        from discrip.showfilm import film_name
        code = parse(path.stem)
        path, kind = Path(f"{film_name(path) or (code[3] if code else '') or path.stem}.mkv"), "movie"
    episode = episode_of(path) if kind != "movie" else None
    folders = [path.parent, path.parent.parent] if episode else [path.parent, path]
    ask: dict = {}
    if episode:
        ask = {"season_number": episode[0], "episode_number": episode[1]}
    prefix = "parent_" if episode else ""
    for f in folders:
        m = re.search(r"tmdb(?:id)?[-=](\d+)", f.name, re.IGNORECASE)
        if m:
            return {**ask, f"{prefix}tmdb_id": int(m.group(1))}
        m = re.search(r"imdb(?:id)?[-=]tt(\d+)", f.name, re.IGNORECASE)
        if m:
            return {**ask, f"{prefix}imdb_id": int(m.group(1))}
    name = path.parent.name
    if episode and re.fullmatch(r"(season|sæson)\s*\d+", name, re.IGNORECASE):
        name = path.parent.parent.name
    if not episode:
        name = path.stem
    m = re.match(r"^(.*?)\s*\((\d{4})\)", strip_id(name))
    ask["query"] = (m.group(1) if m else strip_id(name)).strip().lower()
    if m and not episode:
        ask["year"] = int(m.group(2))
    ask["type"] = "episode" if episode else "movie"
    return ask


# --------------------------------------------------------------------------- OpenSubtitles.com

class Site:
    """OpenSubtitles.com's own interface for programs."""

    def __init__(self, key: str, username: str = "", password: str = "", fetch=None):
        self.key, self.username, self.password = key.strip(), username.strip(), password
        self.fetch = fetch or self._fetch
        self.token, self.api = "", API

    @staticmethod
    def _fetch(url, data, headers, timeout):
        from discrip.thediscdb import _download
        return _download(url, data, headers, timeout)

    def _call(self, url: str, body: dict | None = None) -> dict:
        headers = {"Api-Key": self.key, "User-Agent": f"DiscRip v{__version__}", "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            return json.loads(self.fetch(url, json.dumps(body).encode() if body is not None else None, headers, 30))
        except urllib.error.HTTPError as exc:
            raise self._refused(exc) from exc
        except (OSError, ValueError) as exc:
            raise NotNow(f"OpenSubtitles.com can't be reached ({exc})", AGAIN) from exc

    def _refused(self, exc: urllib.error.HTTPError) -> Exception:
        try:
            told = json.loads(exc.read() or b"{}")
        except (OSError, ValueError):
            told = {}
        told = told if isinstance(told, dict) else {}
        if exc.code == 406 and (told.get("reset_time_utc") or told.get("remaining") is not None):
            return NotNow("today's limit at OpenSubtitles.com is used up", _until(told.get("reset_time_utc") or ""))
        if exc.code == 401:
            self.token = ""
            return Refused("OpenSubtitles.com doesn't accept the username or password (Settings > Identify & series)",
                           AGAIN_KEY)
        if exc.code == 403:
            return Refused("OpenSubtitles.com doesn't accept the key (Settings > Identify & series)", AGAIN_KEY)
        if exc.code == 429 or exc.code >= 500:
            return NotNow(f"OpenSubtitles.com is busy (error {exc.code})", AGAIN)
        return SubsError(f"OpenSubtitles.com said no (error {exc.code}): {told.get('message') or exc.reason}")

    def login(self) -> None:
        if self.token or not (self.username and self.password):
            return
        got = self._call(f"{API}/login", {"username": self.username, "password": self.password})
        host = str(got.get("base_url") or "")
        if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.opensubtitles\.com", host):       # VIPs have a server of their own
            self.api = f"https://{host}/api/v1"
        self.token = str(got.get("token") or "")

    def search(self, ask: dict) -> list[dict]:
        ask = {**ask, "languages": "da", "ai_translated": "exclude", "machine_translated": "exclude"}
        url = f"{self.api}/subtitles?{urllib.parse.urlencode(sorted(ask.items()))}"
        return [d["attributes"] for d in self._call(url).get("data") or [] if isinstance(d.get("attributes"), dict)]

    def download(self, file_id: int) -> str:
        self.login()
        link = str(self._call(f"{self.api}/download", {"file_id": file_id, "sub_format": "srt"}).get("link") or "")
        if not link.startswith("https://"):
            raise SubsError("OpenSubtitles.com gave no subtitle file")
        try:                                                    # another server: it gets neither the key nor the login
            return decode(self.fetch(link, None, {"User-Agent": f"DiscRip v{__version__}"}, 60))
        except OSError as exc:
            raise NotNow(f"the subtitle couldn't be fetched ({exc})", AGAIN) from exc


def _until(stamp: str) -> float:
    """Seconds until "2026-12-30T00:00:00.000Z", between 10 minutes and a day; an hour when it can't be read."""
    try:
        at = calendar.timegm(time.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 3600.0
    return min(86400.0, max(600.0, at - time.time() + 60))


def in_order(found: list[dict], disc_kind: str = "") -> list[dict]:
    """The subtitles worth trying, the likeliest first: made for the same kind of disc, from someone the site
    trusts, then the most fetched. One in several files (CD1, CD2) is left out."""
    words = {"bluray": r"blu-?ray|bd-?rip|br-?rip|bdremux", "dvd": r"dvd"}.get(disc_kind)

    def rank(a):
        return (not (words and re.search(words, a.get("release") or "", re.IGNORECASE)), not a.get("from_trusted"),
                -(a.get("download_count") or 0))
    return sorted((a for a in found if a.get("language") == "da" and len(a.get("files") or []) == 1
                   and a["files"][0].get("file_id") and not a.get("ai_translated") and not a.get("machine_translated")
                   and not a.get("foreign_parts_only")), key=rank)


# --------------------------------------------------------------------------- one file

def ready(cfg) -> bool:
    return bool(cfg.opensubtitles.api_key.strip())


def site_for(cfg, fetch=None) -> Site:
    from discrip import mailer
    try:
        password = mailer.load_password(cfg.state_dir, PASSWORD_FILE)
    except (OSError, ValueError, mailer.MailError) as exc:
        log.warning("The OpenSubtitles password couldn't be read (%s): type it again in Settings", exc)
        password = ""
    return Site(cfg.opensubtitles.api_key, cfg.opensubtitles.username, password, fetch)


def _write(film: Path, out: Path, text: str) -> None:
    if not film.exists():
        raise SubsError("the file was moved or renamed meanwhile")
    tmp = out.with_name(out.name + ".part")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(out)


def add_danish(cfg, tools, path: Path, kind: str, disc_kind: str = "", progress=None, site: Site | None = None,
               fetch=None) -> str:
    """Danish subtitles beside `path`: ADDED (made by a person, from OpenSubtitles.com), FILLED
    (the same, with talk it lacked translated) or MACHINE (the English ones
    translated, when none fits). SubsError when neither can be had, NotNow when it has to wait."""
    say = progress or (lambda text: None)
    path = Path(path)
    why = "there is no OpenSubtitles.com key in Settings"
    if ready(cfg):
        try:
            return find_made(cfg, tools, site or site_for(cfg, fetch), path, kind, disc_kind, say, fetch)
        except AlreadyThere:
            raise
        except (SubsError, Refused) as exc:
            why = str(exc)
            log.info("%s: %s. Its English subtitles are translated instead.", path.name, exc)
    try:
        translate_english(cfg, tools, path, say, fetch)
    except AlreadyThere:
        raise
    except SubsError as exc:
        raise SubsError(f"{why}, and translating didn't work: {exc}") from exc
    return MACHINE


def translate_english(cfg, tools, path: Path, say, fetch=None) -> Path:
    """The file's English subtitle in Danish, by the translator in Settings, put beside it."""
    from discrip import subcheck
    from discrip import subtranslate as tr
    if tools.mkvmerge is None:
        raise SubsError("this needs MKVToolNix")
    try:
        if has_danish(tools.mkvmerge, path):
            raise AlreadyThere("it has Danish subtitles already")
        with tempfile.TemporaryDirectory(prefix="discrip-danish-") as work:
            cues = [tr.Cue(c.start, c.end, spoken(c.text)) for c in english_lines(tools, path, Path(work), say)]
            cues = [c for c in cues if c.text]
            if not cues:
                raise SubsError("no words could be read in its English subtitles")
            done = tr.translate_by_settings(cfg, cues, "eng", "dan", fetch, lambda _f, text: say(text))
    except tr.TranslateError as exc:
        if isinstance(exc.__cause__, OSError):
            raise NotNow(str(exc), AGAIN) from exc
        raise SubsError(str(exc)) from exc
    except subcheck.SubCheckError as exc:
        raise SubsError(str(exc)) from exc
    # Jellyfin shows the part before "da" first, and the language only when that part doesn't name it already:
    # "Danish (computer translated) - SUBRIP - External".
    out = path.with_name(path.stem + ".Danish (computer translated).da.srt")
    _write(path, out, tr.write_srt(done))
    log.info("%s: its English subtitles translated to Danish by a computer (%d lines) and put next to it", path.name, len(done))
    return out


def english_lines(tools, path: Path, work: Path, say) -> list:
    """The file's full English subtitle as text ([subtranslate.Cue])."""
    from discrip import subcheck
    from discrip import subtranslate as tr
    forced = {t["id"] for t in subcheck.subtitle_tracks(tools.mkvmerge, path)
              if t.get("properties", {}).get("forced_track")}
    english = [t for t in tr.tracks(tools.mkvmerge, path) if t.lang == "eng" and t.track_id not in forced]
    if not english:
        raise SubsError("the file has no English subtitles")
    for track in english:
        say("Reading the English subtitles…")
        srt = tr.to_srt(tools.mkvmerge, getattr(tools, "subtitleedit", None), path, track, work,
                        lambda n, of: say(f"Reading the English subtitles: {n} of {of}"))
        cues = tr.parse_srt(decode(srt.read_bytes()))
        if len(cues) >= FEWEST:
            return cues
    raise SubsError("its English subtitles have too few lines")


def fill(cfg, tools, path: Path, cues: list, holes: list[tuple[float, float]], say, fetch=None) -> tuple[list, int]:
    """(the Danish lines with what is said in `holes` translated from the English, how many lines that is). Holes
    with only sounds or a song in the English stay empty. Never stops the rest: the lines as they were."""
    from discrip import subtranslate as tr
    try:
        with tempfile.TemporaryDirectory(prefix="discrip-danish-") as work:
            english = english_lines(tools, path, Path(work), say)
        missing = []
        for a, b in holes:
            said = []
            for c in english:
                start, end = (_seconds(*re.split(r"[:,.]", t)) for t in (c.start, c.end))
                if start > a + NEAR and end < b and spoken(c.text):
                    said.append(tr.Cue(c.start, c.end, spoken(c.text)))
            if len(said) >= GAP_LINES:
                missing += said
        if not missing:
            return cues, 0
        done = tr.translate_by_settings(cfg, missing, "eng", "dan", fetch, lambda _f, text: say(text))
    except translator.Stopped:
        raise
    except Exception as exc:  # noqa: BLE001 - the person's subtitle is still good
        log.warning("%s: talk may be missing in the Danish subtitles around %s, and it couldn't be translated: %s", path.name,
                    ", ".join(f"{int(a // 60)}-{int(b // 60)} min" for a, b in holes), exc)
        return cues, 0
    extra = [(*(_seconds(*re.split(r"[:,.]", t)) for t in (c.start, c.end)), c.text) for c in done]
    return sorted([*cues, *extra], key=lambda c: c[0]), len(extra)


def find_made(cfg, tools, site: Site, path: Path, kind: str, disc_kind: str, say, fetch=None) -> str:
    """The Danish subtitle from OpenSubtitles.com that fits `path` best, put beside it: ADDED, or FILLED when talk
    was missing in it and is translated."""
    from discrip import sublang, subcheck
    mkvmerge = tools.mkvmerge
    if mkvmerge is None:
        raise SubsError("this needs MKVToolNix")
    try:
        if has_danish(mkvmerge, path):
            raise AlreadyThere("it has Danish subtitles already")
        say("Asking OpenSubtitles.com…")
        found = in_order(site.search(what_to_ask(path, kind)), disc_kind)
        if not found:
            raise SubsError("OpenSubtitles.com has no Danish subtitles for it")
        say("Reading the film's own subtitles, to compare the timing…")
        ref = line_starts(mkvmerge, path)
    except subcheck.SubCheckError as exc:
        raise SubsError(str(exc)) from exc
    if len(ref) < FEWEST:
        raise SubsError("OpenSubtitles.com has Danish subtitles, but the file has no subtitles of its own to check "
                        "their timing against")
    why, best = "", None
    for n, a in enumerate(found[:TRIES], 1):
        say(f"Trying subtitle {n} of {min(len(found), TRIES)}…")
        try:
            cues = read_srt(site.download(a["files"][0]["file_id"]))
        except NotNow as exc:
            if best is None:
                raise
            log.info("%s: no more subtitles tried: %s", path.name, exc)
            break
        name = a.get("release") or "?"
        guess = sublang.guess_language(" ".join(w for _, _, w in cues))
        f = fit([c[0] for c in cues], ref)
        if guess.sure and guess.lang != "dan" or not f.ok:
            why = f.why if not f.ok else "it isn't Danish"
            log.info("%s: Danish subtitle \"%s\" isn't used: %s", path.name, name, why)
            continue
        lines = placed(cues, f, ref)
        holes = gaps(lines, ref)
        log.info("%s: Danish subtitle \"%s\" (number %s) fits: %.0f%% of the lines start with the disc's; moved %+.1f s, "
                 "stretched x%.4f; %d stretches without Danish", path.name, name, a["files"][0]["file_id"], f.hits * 100,
                 f.offset, f.scale, len(holes))
        score = f.hits - 0.02 * len(holes)
        if best is None or score > best[0]:
            best = (score, name, lines, holes)
        if f.hits >= GOOD and not holes:
            break                                               # no need to fetch another
    if best is None:
        raise SubsError(f"none of the {min(len(found), TRIES)} Danish subtitles tried fits this version (the last one: {why})")
    _, name, lines, holes = best
    lines, filled = fill(cfg, tools, path, lines, holes, say, fetch) if holes else (lines, 0)
    _write(path, path.with_name(path.stem + ".da.srt"), write_srt(lines))
    log.info("%s: Danish subtitle \"%s\" from OpenSubtitles.com put next to it%s", path.name, name,
             f". {filled} missing lines were translated from the English by a computer" if filled else "")
    return FILLED if filled else ADDED


# --------------------------------------------------------------------------- after the encodes

def what_it_got(state: str, film: str = "movie") -> str:
    """"Danish subtitles from ...": what a file has got, in whole sentences for the owner."""
    if state == MACHINE:
        return ("Danish subtitles translated by a computer from the English ones, because no Danish subtitles from "
                f"OpenSubtitles.com could be used for this {film}. They may sound a little strange.")
    return "Danish subtitles from OpenSubtitles.com." + (
        " Some lines were missing from the Danish subtitles. A computer translated those lines, so they may sound a little "
        "strange." if state == FILLED else "")


class Finder:
    """Looks for the finished encodes you picked one by one, on a thread of its own, so nothing waits for it.
    on_result(job, words): one has got its subtitles, or can't have any."""

    def __init__(self, queue, cfg, tools, on_result=None):
        self.queue, self.cfg, self.tools, self.on_result = queue, cfg, tools, on_result
        self.fetch = None                      # tests
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._not_before = 0.0
        self._with: tuple = ()
        self._stop = False

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        self._stop = True

    def _next(self):
        """The next finished file to look for: not one whose name isn't settled yet."""
        from discrip.jobqueue import DONE
        from discrip.libcheck import answers
        for j in list(self.queue.jobs):
            if j.danish != DUE or j.status != DONE or j.review or j.names_due or j.ask_with or j.xxx == "wanted" \
                    or j.part:
                continue
            if Path(j.dst).is_file():
                return j
            if answers(Path(j.dst).parent):    # moved away or deleted (not just a drive that is off)
                self._settle(j, "the file isn't there any more")
        return None

    def _settle(self, job, why: str = "", state: str = NONE) -> None:
        self.queue.update(job, danish=state, danish_why=why)
        if self.on_result:
            self.on_result(job, f"No Danish subtitles: {why}" if state == NONE else f"It now has {what_it_got(state)}")

    def kick(self) -> None:
        """Start looking, if there is something to look for and it isn't running or waiting."""
        o = self.cfg.opensubtitles
        now_with = (o.api_key, o.username, self.cfg.translate.engine)
        if self._stop or (time.monotonic() < self._not_before and now_with == self._with):
            return
        if not any(j.danish == DUE for j in list(self.queue.jobs)):
            return
        with self._lock:
            if self.busy:
                return
            self._with = now_with
            self._not_before = time.monotonic() + 60       # files that can't be looked for yet: again in a minute
            self._thread = threading.Thread(target=self._run, name="danish-subtitles", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        site = site_for(self.cfg, self.fetch)
        while not self._stop:
            job = self._next()
            if job is None:
                return
            name = job.label or Path(job.dst).name
            try:
                self._settle(job, state=add_danish(self.cfg, self.tools, Path(job.dst), job.kind, job.disc_kind,
                                                   site=site, fetch=self.fetch))
            except translator.Stopped as exc:
                log.info("Danish subtitles for %s: %s. They are made the next time.", name, exc)
                return
            except NotNow as exc:
                self._not_before = time.monotonic() + exc.wait
                log.warning("Danish subtitles for %s have to wait: %s. DiscRip tries again by itself.", name, exc)
                return
            except SubsError as exc:
                self._settle(job, str(exc))
                log.info("%s gets no Danish subtitles: %s", name, exc)
            except Exception as exc:  # noqa: BLE001 - the film is fine without
                self._settle(job, str(exc))
                log.warning("Looking for Danish subtitles for %s failed: %s", name, exc)
