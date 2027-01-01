"""Is this episode file really that episode? Its subtitles are read as text and held up against what
TMDB says happens in each episode of the season.

Each episode's summary (Danish and English) gives its telling words: names of guest characters,
places, things ("Halloween", "græskar"). They are held up against the Danish and the English subtitles, the
files' lengths against the episodes' lengths, and all files of the season are matched at once (epmatch.py).
Files that clearly hold each other's episodes get each other's names by themselves; you are asked only when
the evidence leans that way without being solid."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from discrip import epmatch
from discrip.logsetup import log

# leans: maybe another file's episode, not surely enough to change a name by itself
CONFIRMED, OTHER, LEANS, UNSURE, UNREAD = "confirmed", "other", "leans", "unsure", "unread"

# everyday words, Danish and English, that tell nothing about an episode
STOP = set("""
alle aldrig allerede andre anden andet at bare begge blev bliver blive både chance comes come could dag dage
dagen dags denne dens dermed deres derfor dette disse doing done down efter eller ellers en end endnu ender
ends engang enhver ever every finder finde first flere fordi foran from fået går gang gange gennem gerne gets
going gøre gør godt good great have havde having hele helt hende hendes henne hans hver hvad hvem hver hvilke
hvis hvor hvordan hvorfor ikke ind inden into ingen intet jeres just kan kunne kommer komme kun lade lidt lige
like lille længe make makes man mange med meget mens mere mest mine much must måske nogen noget nogle more
most needs never next nogle når nu næste også omkring only other over over sammen samme selv siden sider sig
sige siger sine sit skal skulle some soon start starts still such sådan take takes than that their them then
there these they thing things think this those through time times too tror under until upon very vil ville
want wants well were what when where which while will with without would years year your først store stor
blevet bliver tager tage tog giver give gave efter ved vores være været været håber prøver forsøger beslutter
decides tries try trying finally meanwhile however help helps tells told asks about after again against also
another around back because been before being better between both cannot during each even find finds friend
friends gets give gives here himself herself into later least life little live long look looking lose love
made meet meets night nights only right same says should show side something soon still tell their them
himself thinks those three together turn turns after where while year years venner venn ven vennerne aften
aftenen hjem hjemme hans hende sammen deres
""".split())

MIN_WORD = 4


def words(text: str) -> list[str]:
    """The words of a text, lower case, at least 4 letters ('Halloween-fest' -> 'halloween', 'fest')."""
    return [w for w in re.findall(r"[^\W\d_]+", (text or "").lower()) if len(w) >= MIN_WORD]


def keywords(summary: str) -> set[str]:
    return {w for w in words(summary) if w not in STOP}


class Spoken:
    """The words of an episode's subtitles and how often each is said, a word also counted as the
    start of a longer one ('græskar' in 'græskardragt'; Danish glues words together)."""

    def __init__(self, text: str):
        self.counts = Counter(words(text))
        self.keys = sorted(self.counts)

    def count(self, word: str) -> int:
        return epmatch.said(self, word)

    def __bool__(self) -> bool:
        return sum(self.counts.values()) >= 100      # too few words read: nothing to go on


@dataclass
class Verdict:
    file: Path
    episode: int | None                    # the episode the file is named as
    result: str                            # CONFIRMED, OTHER, LEANS, UNSURE or UNREAD
    best: int | None = None                # the episode its subtitles fit best
    evidence: list[str] = field(default_factory=list)   # the telling words found, for the best one

    def text(self, titles: dict[str, str] | None = None) -> str:
        name = (lambda n: f"E{n}" + (f" {titles[str(n)]}" if titles and titles.get(str(n)) else ""))
        ev = ", ".join(self.evidence[:6])
        if self.result == CONFIRMED:
            return f"{name(self.episode)}: confirmed ({ev})"
        if self.result == OTHER:
            return f"{name(self.episode)}: looks more like {name(self.best)} ({ev})"
        if self.result == LEANS:
            return f"{name(self.episode)}: may be {name(self.best)} ({ev or 'by its length'})"
        if self.result == UNREAD:
            return f"{self.file.name}: its subtitles couldn't be read"
        return f"{name(self.episode) if self.episode else self.file.name}: nothing speaks against its name"


# --- the pieces it needs ----------------------------------------------------------------------------

def summaries(api_key: str, tmdb_id: int, season: int, fetch: Callable | None = None,
              minutes: dict[int, int] | None = None) -> dict[int, str]:
    """{episode number: its TMDB summary in Danish and in English}. {} when TMDB can't be asked. Each
    episode's length is put in `minutes`."""
    from discrip import series
    fetch = fetch or series._urllib_fetch
    headers, key_param = series._tmdb_auth(api_key)
    out: dict[int, str] = {}
    for lang in ("da-DK", "en-US"):
        try:
            q = urllib.parse.urlencode({**key_param, "language": lang})
            data = json.loads(fetch(f"{series.TMDB_API}/tv/{tmdb_id}/season/{season}?{q}", None, headers, 10))
        except Exception as exc:  # noqa: BLE001 - optional
            log.info("TMDB episode summaries (%s): %s", lang, exc)
            continue
        for e in data.get("episodes") or []:
            n = e.get("episode_number")
            if isinstance(n, int):
                if minutes is not None and e.get("runtime"):
                    minutes[n] = int(e["runtime"])
                out[n] = (out.get(n, "") + "\n" + (e.get("name") or "") + "\n" + (e.get("overview") or "")).strip()
    return out


def for_the_discs(summ: dict[int, str], titles: dict[str, str]) -> dict[int, str]:
    """TMDB's summaries numbered as on the discs, when those have more episodes than TMDB's list (a
    two-part finale it counts as one): both halves get the summary they share, so neither is taken for the other."""
    from discrip import imdb, series
    listed = {int(k): v for k, v in titles.items() if str(k).isdigit() and int(k) >= 1}
    if len(listed) <= len(summ):
        return summ
    by_name = {imdb.key(line): text for text in summ.values() for line in text.split("\n") if line}
    out: dict[int, str] = {}
    for n in sorted(listed):
        text = by_name.get(imdb.key(listed[n]))
        if text is None and n + 1 in listed and series.part_names(listed[n].removesuffix(" (1)"))[0] == listed[n]:
            text = by_name.get(imdb.key(listed[n].removesuffix(" (1)")))       # 'The End (1)' is TMDB's 'The End'
        if text is None and n - 1 in out and series.part_names(listed[n - 1])[1] == listed[n]:
            text = out[n - 1]
        if text is not None:
            out[n] = text
    return out or summ


_EP_RE = re.compile(r"S(\d{1,2})\s*\.?\s*E(\d{1,3})", re.IGNORECASE)


def episode_of(path: Path) -> tuple[int, int] | None:
    """(season, episode) from a file name: 'S1.E6 ∙ The Slutty Pumpkin.mp4', 'Show - S01E06.mkv'."""
    m = _EP_RE.search(path.stem)
    return (int(m.group(1)), int(m.group(2))) if m else None


_taken: dict = {}            # the last rip read whole: {"file": ..., track id: its .sup}


def _sup(mkvmerge, path: Path, track: dict, tracks: list[dict], langs: tuple[str, ...], work: Path) -> bytes:
    """A Blu-ray subtitle track. A finished file's is read by its index. A rip has to be read whole: then the first
    track of each language is taken out at once, so that it is read one time, not once per language."""
    from discrip import diskturn, mkvsubs, proc
    from discrip.tracknames import mkvtoolnix_tool
    number = track.get("properties", {}).get("number")
    quick = mkvsubs.pgs_track(path, number) if number else None
    if quick:
        return quick
    st = path.stat()
    file = (str(path), st.st_size, st.st_mtime_ns)
    if _taken.get("file") != file or track["id"] not in _taken:
        wanted = {track["id"]}
        for lang in langs:
            wanted |= set([t["id"] for t in tracks if t.get("properties", {}).get("language") == lang
                           and "PGS" in (t.get("codec") or "").upper()][:1])
        diskturn.wait()                                  # a cut or the next encode goes first
        outs = {tid: work / f"t{tid}.sup" for tid in sorted(wanted)}
        r = proc.capture(mkvtoolnix_tool(mkvmerge, "mkvextract").cmd(
            path, "tracks", *[f"{tid}:{out}" for tid, out in outs.items()]))
        _taken.clear()
        if r.returncode >= 2:
            return b""
        _taken.update({tid: out.read_bytes() if out.exists() else b"" for tid, out in outs.items()}, file=file)
    return _taken.pop(track["id"])


def subtitle_text(mkvmerge, path: Path, langs: tuple[str, ...] = ("dan", "eng"), only: str = "") -> str:
    """The words of the file's subtitles: the first one in `langs` order that can be read (a text
    track as it is, a DVD track through Tesseract). '' when none can. only: just that language's tracks."""
    from discrip import proc, vobsub
    from discrip.subcheck import subtitle_tracks
    tracks = subtitle_tracks(mkvmerge, path)
    language = lambda t: t.get("properties", {}).get("language", "")     # noqa: E731
    order = sorted((t for t in tracks if not only or language(t) == only),
                   key=lambda t: langs.index(language(t)) if language(t) in langs else 99)
    for t in order:
        codec = (t.get("codec") or "").upper().replace(" ", "")
        lang = t.get("properties", {}).get("language", "dan")
        with tempfile.TemporaryDirectory(prefix="discrip-epcheck-") as tmp:
            work = Path(tmp)
            if "VOBSUB" in codec:
                got = vobsub.extract(mkvmerge, path, t["id"], work)
                if got:
                    text = vobsub.read_text(vobsub.pictures(*got), "dan" if lang == "dan" else "eng")
                    if text.strip():
                        return text
            elif "PGS" in codec:
                text = vobsub.read_text(vobsub.sup_pictures(_sup(mkvmerge, path, t, tracks, langs, work)),
                                        "dan" if lang == "dan" else "eng")
                if text.strip():
                    return text
            elif "SUBRIP" in codec or "SRT" in codec or "TEXT" in codec:
                from discrip.tracknames import mkvtoolnix_tool
                src = path
                if path.suffix.lower() != ".mkv":
                    src = work / "subs.mkv"
                    proc.capture(mkvmerge.cmd("-q", "-o", src, "-D", "-A", "-s", str(t["id"]), path))
                    tid = 0
                else:
                    tid = t["id"]
                out = work / "t.srt"
                proc.capture(mkvtoolnix_tool(mkvmerge, "mkvextract").cmd(src, "tracks", f"{tid}:{out}"))
                if out.exists():
                    return out.read_text(encoding="utf-8-sig", errors="replace")
    return ""


def check_files(files: list[Path], summaries_: dict[int, str], read: Callable[[Path], str],
                progress: Callable[[int, int, Path], None] | None = None, background: list[Path] = (),
                english: Callable[[Path], str] | None = None, lengths: dict[Path, int] | None = None,
                minutes: dict[int, int] | None = None, exact: dict[int, list[int]] | None = None,
                discs: list[list[int]] = ()) -> list[Verdict]:
    """A verdict for each episode file of one season, all of them matched at once. background: more files of
    the season; `english` reads a file's English subtitles too, when `read` gives another language."""
    everything = [*files, *(b for b in background if b not in files)]
    texts: list[list[Spoken]] = [[], []]
    for i, f in enumerate(everything):
        if progress and i < len(files):
            progress(i, len(files), f)
        texts[0].append(Spoken(read(f)))
        texts[1].append(Spoken(english(f) if english else ""))
    kws = {ep: keywords(text) for ep, text in summaries_.items()}
    words_ = sorted(set().union(*kws.values())) if kws else []
    score = [dict.fromkeys(kws, 0.0) for _ in everything]
    why: list[dict] = [{ep: {} for ep in kws} for _ in everything]
    for spoken in texts:
        got, telling = epmatch.text_scores({k: [s.count(k) if s else 0 for s in spoken] for k in words_},
                                           [sum(s.counts.values()) if s else 0 for s in spoken], kws)
        for f in range(len(everything)):
            for ep in kws:
                score[f][ep] += got[f][ep]
                for w, k in telling[f][ep]:
                    why[f][ep][k] = max(w, why[f][ep].get(k, 0.0))

    def evidence(f, ep):
        found = why[f].get(ep) or {}
        return sorted(found, key=lambda k: -found[k])
    named = [(se[1] if (se := episode_of(f)) else None) for f in everything]
    first = {ep: i for i, ep in reversed(list(enumerate(named))) if ep in kws}      # one file per episode
    use = sorted(first.values())
    ln, was_exact = epmatch.length_scores([(lengths or {}).get(everything[i], 0) for i in use],
                                          [named[i] for i in use], minutes or {}, exact)
    readable = [bool(texts[0][i] or texts[1][i]) for i in range(len(everything))]
    m = epmatch.match([named[i] for i in use], [score[i] for i in use], ln, [readable[i] for i in use], discs,
                      was_exact)
    out = {i: Verdict(f, named[i], UNSURE if readable[i] else UNREAD, None) for i, f in enumerate(everything)}
    for at, i in enumerate(use):
        if readable[i] and m.margin[at] >= epmatch.SURE_NEXT and evidence(i, named[i]):
            out[i] = Verdict(everything[i], named[i], CONFIRMED, named[i], evidence(i, named[i]))
        if at in m.stray:
            out[i] = Verdict(everything[i], named[i], OTHER, m.stray[at], evidence(i, m.stray[at]))
    for c in m.changes:
        for at, nxt in zip(c.ring, c.ring[1:] + c.ring[:1]):
            i, ep = use[at], named[use[nxt]]
            out[i] = Verdict(everything[i], named[i], OTHER if c.sure else LEANS, ep, evidence(i, ep))
    return [out[i] for i in range(len(everything)) if i < len(files) or i in use]


def fixes(verdicts: list[Verdict], result: str = OTHER) -> list[list[Verdict]]:
    """Files whose names go round: each holds the next one's episode, the last the first one's
    ([E7, E8]: a swap; [E13, E14, E15]: E13 holds E14, E14 holds E15, E15 holds E13). Smallest episode
    first. result=LEANS: the ones that only may be."""
    by_ep = {v.episode: v for v in verdicts if v.episode is not None}
    out, seen = [], set()
    for start in verdicts:
        if start.result != result or start.episode in seen:
            continue
        ring, v = [start], by_ep.get(start.best)
        while v is not None and v is not start and v not in ring and v.best is not None and v.result == result:
            ring.append(v)
            v = by_ep.get(v.best)
        if v is start and len(ring) >= 2:
            k = ring.index(min(ring, key=lambda r: r.episode))
            ring = ring[k:] + ring[:k]
            seen |= {r.episode for r in ring}
            out.append(ring)
    return out


# --- for DiscRip: a folder of episodes, after an encode ---------------------------------------------

VIDEO = {".mkv", ".mp4", ".m4v"}


@dataclass
class Season:
    tmdb_id: int
    season: int
    titles: dict[str, str]                 # {"7": "Matchmaker"}
    discs: list = field(default_factory=list)       # the episodes of each disc ripped ([[1..8], [9..16]])
    runtimes: list = field(default_factory=list)    # TMDB's minutes of each episode


def find_season(cfg, show_dir: Path, season: int, fetch: Callable | None = None) -> Season | None:
    """The TMDB show of a show's folder: from a series session of that show, else the id in the folder's name
    ("Lost (2004) [tmdbid-4607]"), else a TMDB search by the name."""
    from discrip import series
    from discrip.naming import strip_id
    known, plain = series.folder_tmdb_id(show_dir.name), strip_id(show_dir.name).strip()
    name = re.sub(r"\s*\(\d{4}\)\s*$", "", plain)

    def its(s) -> bool:
        return bool(s.tmdb_id) and (s.tmdb_id == known if known else
                                    series.same_show(s.show, plain) or series.same_show(s.show, name))
    for s in series.SessionStore(cfg.state_dir).all():
        if s.season == season and its(s):
            discs = [sorted(d["episodes"]) for d in s.discs.values() if d.get("episodes") and not d.get("forgotten")]
            return Season(s.tmdb_id, season, dict(s.episode_titles), discs, list(s.episode_runtimes or []))
    for s in series.SessionStore(cfg.state_dir).all():
        if its(s):
            return Season(s.tmdb_id, season, {})
    if known:
        return Season(known, season, {})
    if not cfg.tmdb.api_key:
        return None
    year = re.search(r"\((\d{4})\)\s*$", plain)
    found = series.tmdb_search(cfg.tmdb.api_key, "tv", name, int(year.group(1)) if year else None, fetch)
    return Season(int(found["id"]), season, {}) if found else None


def cached_reader(cfg, mkvmerge, only: str = "") -> Callable[[Path], str]:
    """subtitle_text, kept in DiscRip's cache per file (and its size and time), so a file is read once.
    only="eng": the English subtitles of a file whose Danish ones are read as well ('' when it has just one)."""
    import hashlib
    folder = Path(cfg.cache_dir) / "epcheck"

    def read(path: Path) -> str:
        try:
            st = path.stat()
        except OSError:
            return ""
        key = hashlib.sha1(f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:20]
        hit = folder / f"{key}{'-' + only if only else ''}.txt"
        if hit.exists():
            return hit.read_text(encoding="utf-8")
        none = False
        if only:
            from discrip.subcheck import SubCheckError, subtitle_tracks
            try:
                has = {t.get("properties", {}).get("language", "") for t in subtitle_tracks(mkvmerge, path)}
            except SubCheckError:
                return ""
            none = not {only, "dan"} <= has               # `read` without only= has read the English ones
        log.info("Reading the %ssubtitles of %s as text, to check which episode it is",
                 "English " if only else "", path.name) if not none else None
        text = "" if none else subtitle_text(mkvmerge, path, only=only)
        if text.strip() or none:
            folder.mkdir(parents=True, exist_ok=True)
            hit.write_text(text, encoding="utf-8")
        return text
    return read


def season_files(folder: Path, season: int) -> list[Path]:
    """The episode files of one season in a folder (named SxEy)."""
    out = []
    for p in sorted(folder.iterdir()) if folder.is_dir() else []:
        se = episode_of(p) if p.suffix.lower() in VIDEO and not p.name.startswith(".") else None
        if se and se[0] == season and ".incomplete" not in p.name and "CHECK-ME" not in p.name:
            out.append(p)
    return out


def check(cfg, tools, files: list[Path], fetch: Callable | None = None,
          progress: Callable[[int, int, Path], None] | None = None,
          sources: dict[Path, Path] | None = None,
          lengths: dict[Path, int] | None = None, films: set[Path] = frozenset()) -> tuple[list[Verdict], dict[str, str]]:
    """Check episode files of one season of one show; the rest of that season's files in the folder
    are compared with too. ([verdicts], episode titles). sources: the file to read for a name that
    isn't written yet (the ripped file of an episode still to be encoded). Raises ValueError when
    it can't be done."""
    from discrip import vobsub
    if not files:
        raise ValueError("no episode files")
    se = episode_of(files[0])
    if se is None:
        raise ValueError(f"{files[0].name} isn't named as an episode (S1E1)")
    season = se[0]
    folder = files[0].parent
    show_dir = folder.parent if re.match(r"(?i)season\s*\d+|specials", folder.name) else folder
    if vobsub.find_tesseract() is None:
        raise ValueError("reading DVD and Blu-ray subtitles needs Tesseract (Subtitle Edit brings one)")
    if not cfg.tmdb.api_key:
        raise ValueError("the episode summaries come from TMDB: it needs a TMDB key (Settings)")
    found = find_season(cfg, show_dir, season, fetch)
    if found is None:
        raise ValueError(f"TMDB doesn't know a show called {show_dir.name!r}")
    minutes: dict[int, int] = {}
    summ = summaries(cfg.tmdb.api_key, found.tmdb_id, season, fetch, minutes)
    if not summ:
        raise ValueError(f"TMDB has no episode summaries for season {season}")
    summ = for_the_discs(summ, found.titles)
    titles = found.titles or {str(k): v.split("\n")[0] for k, v in summ.items()}
    rest = [p for p in season_files(folder, season) if p not in files and p not in films]
    rest += [p for p in sources or {} if p.parent == folder and (episode_of(p) or (None,))[0] == season
             and p not in files and p not in rest]                         # still to be encoded

    def at(f: Path) -> Path:                       # its ripped file, while there is one
        src = (sources or {}).get(f)
        return src if src and src.is_file() else f
    base, eng = cached_reader(cfg, tools.mkvmerge), cached_reader(cfg, tools.mkvmerge, "eng")
    # a file's own length first: the queue's is of what was ripped, and names may have been changed outside it
    lengths = {**(lengths or {}), **{f: n for f in (*files, *rest) if (n := file_length(tools.mkvmerge, at(f)))}}
    if found.runtimes:                             # numbered as on the discs
        minutes = {i: m for i, m in enumerate(found.runtimes, 1) if m}
    verdicts = check_files(files, summ, lambda f: base(at(f)), progress, rest, lambda f: eng(at(f)), lengths, minutes,
                           _exact_lengths(cfg, show_dir, season), found.discs)
    return verdicts, titles


def file_length(mkvmerge, path: Path) -> int:
    """How long a video file runs, in seconds (0: can't be told)."""
    try:
        if path.suffix.lower() in (".mp4", ".m4v"):
            return _mp4_length(path)
        from discrip.verify import probe
        got = probe(path, mkvmerge, None) if path.is_file() else None
        return round(got.duration or 0) if got else 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log.debug("%s: length not read: %s", path.name, exc)
        return 0


def _mp4_length(path: Path) -> int:
    """The length an .mp4 gives in its header (moov/mvhd)."""
    with path.open("rb") as f:
        end = f.seek(0, 2)
        pos = 0
        while pos + 8 <= end:
            f.seek(pos)
            head = f.read(16)
            size, kind, skip = int.from_bytes(head[:4], "big"), head[4:8], 8
            if size == 1:
                size, skip = int.from_bytes(head[8:16], "big"), 16
            if size == 0:
                size = end - pos
            if size < skip:
                break
            if kind == b"moov":
                pos, end = pos + skip, pos + size
                continue
            if kind == b"mvhd":
                f.seek(pos + skip)
                b = f.read(32)
                scale, long = (b[20:24], b[24:32]) if b[0] == 1 else (b[12:16], b[16:20])
                per = int.from_bytes(scale, "big")
                return round(int.from_bytes(long, "big") / per) if per else 0
            pos += size
    return 0


def _exact_lengths(cfg, show_dir: Path, season: int) -> dict[int, list[int]]:
    """TheDiscDB's lengths of a season's episodes, to the second ({} when it hasn't got them)."""
    from discrip import identify
    from discrip.naming import strip_id
    if not getattr(getattr(cfg, "thediscdb", None), "enabled", False):
        return {}
    m = re.match(r"(.*?)\s*(?:\((\d{4})\))?\s*$", strip_id(show_dir.name).strip())
    try:
        got = identify.thediscdb_client(cfg).show_episode_lengths(m.group(1), int(m.group(2)) if m.group(2) else None)
    except Exception as exc:  # noqa: BLE001 - only makes the check better
        log.info("TheDiscDB episode lengths: %s", exc)
        return {}
    return {e: v for (s, e), v in got.items() if s == season}


def queue_sources(queue) -> dict[Path, Path]:
    """The ripped file to read for each episode in the queue. An encoded one is read in the library: its ripped
    file was deleted, and a later title may have its old name."""
    from discrip import jobqueue
    with queue._lock:
        return {Path(j.dst): Path(j.src) for j in queue.jobs if j.kind == "episode" and j.status != jobqueue.FAILED
                and not (j.status == jobqueue.DONE and j.delete_raw) and Path(j.src).is_file()}


def queue_lengths(queue) -> dict[Path, int]:
    """How long each episode in the queue is, by the name it has."""
    with queue._lock:
        return {Path(j.dst): j.expected_duration for j in queue.jobs if j.kind == "episode" and j.expected_duration}


LOOKS = "Its subtitles look like "               # how a flag of this check begins
MAYBE = "Its name may be mixed up with "
_ONE = threading.Lock()                           # one season at a time
WAIT_FOR_ENCODE = 6 * 3600                        # seconds a name waits for an encode that is running


def _without_flag(flag: str) -> str:
    """A job's flag without what an earlier check said."""
    return "; ".join(p for p in flag.split("; ") if p and not p.startswith((LOOKS, MAYBE)))


def after_rip(cfg, tools, queue, disc_key: str) -> None:
    """Right after a series disc is ripped: check its episodes (and the season's earlier ones once more, now
    that there is more to compare with) and put names right that are surely mixed up. Never raises."""
    from discrip import jobqueue
    if not getattr(cfg.behavior, "check_episodes", True) or not disc_key:
        return
    with queue._lock:
        jobs = [j for j in queue.jobs if j.disc_key == disc_key and j.kind == "episode"
                and j.status != jobqueue.FAILED and not j.review and episode_of(Path(j.dst))]
    if jobs:
        season_check(cfg, tools, queue, jobs)


def catch_up(cfg, tools, queue) -> None:
    """When DiscRip starts: the checks that were cut off, and the warnings of an earlier check, looked at again."""
    from discrip import jobqueue
    if not getattr(cfg.behavior, "check_episodes", True):
        return
    seasons: dict[tuple, list] = {}
    with queue._lock:
        for j in queue.jobs:
            se = episode_of(Path(j.dst)) if j.kind == "episode" and j.status != jobqueue.FAILED and not j.review else None
            if se and (j.names_due or (LOOKS in j.flag and not j.names_ok)):
                seasons.setdefault((str(Path(j.dst).parent), se[0]), []).append(j)
    for jobs in seasons.values():
        jobs = [j for j in jobs if Path(j.dst).is_file() or (j.status != jobqueue.DONE and Path(j.src).is_file())]
        if jobs:
            season_check(cfg, tools, queue, jobs)


def season_check(cfg, tools, queue, jobs: list) -> None:
    """Check the season these episodes belong to, and act on it. Never raises."""
    from discrip import vobsub
    if vobsub.find_tesseract() is None or not cfg.tmdb.api_key:
        return
    with _ONE:
        for j in jobs:
            queue.update(j, names_due=True)
        try:
            verdicts, titles = check(cfg, tools, [Path(j.dst) for j in jobs], sources=queue_sources(queue),
                                     lengths=queue_lengths(queue),
                                     films={Path(j.dst) for j in list(queue.jobs) if j.kind == "showfilm"})
        except Exception as exc:  # noqa: BLE001 - only a check
            log.info("Couldn't check which episodes the disc's titles are: %s", exc)
            return
        for v in verdicts:
            log.info("Episode check: %s", v.text(titles))
        if act_on(cfg, queue, verdicts, titles):
            for j in jobs:
                queue.update(j, names_due=False)


def act_on(cfg, queue, verdicts: list[Verdict], titles: dict[str, str]) -> bool:
    """Surely mixed-up names are put right; what only leans that way becomes a question (Job.ask_with); old
    warnings that no longer hold go. False when a name couldn't be changed now and has to be tried again."""
    from discrip import jobqueue
    with queue._lock:
        by_name = {Path(j.dst): j for j in queue.jobs if j.kind == "episode" and j.status != jobqueue.FAILED}
    done, told = True, set()
    for ring, sure in [(r, True) for r in fixes(verdicts)] + [(r, False) for r in fixes(verdicts, LEANS)]:
        jobs = [by_name.get(v.file) for v in ring]
        if None in jobs or any(j.names_ok or j.renamed or j.review for j in jobs):      # you have named them
            continue
        told |= {v.file for v in ring}
        if sure:
            done = _put_right(cfg, queue, jobs) and done
            continue
        ids = [j.id for j in jobs]
        for j, v in zip(jobs, ring):
            note = f"{MAYBE}E{v.best}" + (f" ({', '.join(v.evidence[:4])})" if v.evidence else "")
            queue.update(j, ask_with=ids, flag="; ".join(p for p in (_without_flag(j.flag), note) if p))
    for v in verdicts:
        j = by_name.get(v.file)
        if j is None or v.file in told:
            continue
        flag = _without_flag(j.flag)
        if v.result == OTHER and not (j.names_ok or j.renamed):
            look = v.text(titles).split("looks more like ")[-1]
            flag = "; ".join(p for p in (flag, f"{LOOKS}{look} (right-click → Check episodes… to see the whole "
                                               "season)") if p)
        if flag != j.flag or j.ask_with:
            if j.flag != flag and not flag:
                log.info("%s: the warning about its name is gone, it is right", j.label)
            queue.update(j, flag=flag, ask_with=[])
    return done


def _put_right(cfg, queue, jobs: list) -> bool:
    """Give the files of a ring their right names, when none of them is being encoded any more."""
    from discrip import jobqueue
    before, until = [j.dst for j in jobs], time.monotonic() + WAIT_FOR_ENCODE
    labels = ", ".join(j.label for j in jobs)
    if any(j.status == jobqueue.RUNNING for j in jobs):
        log.info("%s hold each other's episodes: their names are put right when the encode is done", labels)
    while any(j.status == jobqueue.RUNNING for j in jobs):
        if time.monotonic() > until:
            return False
        time.sleep(2)
    if [j.dst for j in jobs] != before or any(j.status == jobqueue.FAILED for j in jobs):
        return False                              # renamed or failed meanwhile
    try:
        rotate_jobs(queue, jobs, cfg.state_dir)
    except OSError as exc:
        log.warning("%s hold each other's episodes, but their names couldn't be changed: %s", labels, exc)
        return False
    ids = [j.id for j in jobs]
    for j in jobs:
        queue.update(j, swapped=ids, swap_told=False, ask_with=[], flag=_without_flag(j.flag))
    log.warning("%s held each other's episodes (their subtitles and lengths say so): their names are %s. "
                "Right-click one → Undo name swap to take it back", labels, "swapped" if len(jobs) == 2 else "moved round")
    return True


def answer(queue, job, swap: bool, state_dir: Path | None = None) -> None:
    """Your answer to "are these mixed up?": change the names, or keep them (it isn't asked again)."""
    jobs = [queue.get(i) for i in job.ask_with]
    jobs = [j for j in jobs if j is not None]
    if swap and len(jobs) == len(job.ask_with):
        ids = [j.id for j in jobs]
        rotate_jobs(queue, jobs, state_dir)
        for j in jobs:
            queue.update(j, swapped=ids, swap_told=True)
    for j in jobs:
        queue.update(j, ask_with=[], names_ok=True, flag=_without_flag(j.flag))


def can_undo_swap(queue, job) -> bool:
    from discrip import jobqueue
    jobs = [queue.get(i) for i in job.swapped]
    return len(jobs) >= 2 and all(j is not None and j.swapped == job.swapped and j.status == jobqueue.DONE for j in jobs)


def undo_swap(queue, job, state_dir: Path | None = None) -> str:
    """The names from before the check changed them. They count as yours from now on: it won't change them again."""
    if not can_undo_swap(queue, job):
        raise ValueError("There is no name swap to undo")
    jobs = [queue.get(i) for i in job.swapped]
    rotate_jobs(queue, jobs[::-1], state_dir)
    for j in jobs:
        queue.update(j, swapped=[], names_ok=True)
    return "Back to the names from before: " + ", ".join(j.label for j in jobs)


def _swap_files(a: Path, b: Path) -> None:
    """Two files (and what lies beside them with the same name: subtitles, pictures) get each other's names.
    Raises OSError, and changes nothing, when one can't be renamed."""
    def group(p: Path) -> list[tuple[Path, str]]:
        return [(q, q.name[len(p.stem):]) for q in sorted(p.parent.iterdir())
                if q.is_file() and q.name.startswith(p.stem + ".") and ".swapping" not in q.name]
    if not a.exists() or not b.exists() or any(".swapping" in q.name for q in a.parent.iterdir()
                                               if q.name.startswith(a.stem + ".")):
        raise OSError("one of the files is gone, or a half-done swap is in the way")
    ga, gb = group(a), group(b)
    moves = ([(q, q.with_name(q.name + ".swapping")) for q, _ in ga]
             + [(q, a.with_name(a.stem + rest)) for q, rest in gb]
             + [(q.with_name(q.name + ".swapping"), b.with_name(b.stem + rest)) for q, rest in ga])
    done = []
    try:
        for old, new in moves:
            if new.exists():
                raise OSError(f"{new.name} is in the way")
            old.rename(new)
            done.append((old, new))
    except OSError:
        for old, new in reversed(done):
            new.rename(old)
        raise


def swap_jobs(queue, ja, jb, state_dir: Path | None = None) -> None:
    """Two episodes hold each other's episode: each gets the other's name. An encoded one's file is
    renamed; one still to be encoded just gets the other's name for when it is. Raises OSError, and
    changes nothing, when one is being encoded or a file can't be renamed."""
    from discrip import jobqueue
    if jobqueue.RUNNING in (ja.status, jb.status):
        raise OSError("one of them is being encoded right now")
    da, db = Path(ja.dst), Path(jb.dst)
    done_a, done_b = ja.status == jobqueue.DONE, jb.status == jobqueue.DONE
    if done_a and done_b:
        _swap_files(da, db)
    elif done_a or done_b:
        src, dst = (da, db) if done_a else (db, da)
        if dst.exists():
            raise OSError(f"{dst.name} is in the way")
        src.rename(dst)
    la, ta = ja.label, ja.title_tag
    queue.update(ja, dst=str(db), label=jb.label, title_tag=jb.title_tag, flag=_without_flag(ja.flag))
    queue.update(jb, dst=str(da), label=la, title_tag=ta, flag=_without_flag(jb.flag))
    if state_dir is not None and ja.disc_key and jb.disc_key == ja.disc_key:
        _swap_on_disc(Path(state_dir), ja.disc_key, episode_of(da), episode_of(db))


def rotate_jobs(queue, jobs: list, state_dir: Path | None = None) -> None:
    """Each job's file holds the next one's episode (the last one's the first one's): each gets the
    next one's name. Done as swaps, one after another: a swap that can't be done stops it there
    (raises OSError) with every name so far still a whole set."""
    for k in range(len(jobs) - 1):
        # jobs[k] gets jobs[k+1]'s name (right), and jobs[k+1] the name jobs[k] had: the first one's,
        # which the next swap hands on to jobs[k+2]; the last one keeps it
        swap_jobs(queue, jobs[k], jobs[k + 1], state_dir)


def swap_names(queue, a: Path, b: Path, state_dir: Path | None = None) -> None:
    """Give two episode files each other's names (their queue entries too, and the disc they came
    from remembers it, so it is named right next time). Nothing changes if a name can't be given."""
    ja = jb = None
    if queue is not None:
        with queue._lock:
            ja = next((j for j in queue.jobs if Path(j.dst) == a), None)
            jb = next((j for j in queue.jobs if Path(j.dst) == b), None)
    if ja and jb:
        swap_jobs(queue, ja, jb, state_dir)
        return
    _swap_files(a, b)


def _swap_on_disc(state_dir: Path, disc_key: str, ea, eb) -> None:
    from discrip.titlepick import KnownDiscs
    if not ea or not eb:
        return
    known = KnownDiscs(state_dir / "known_discs.json")
    content_hash = None if disc_key.startswith("label:") else disc_key
    label = disc_key[6:] if content_hash is None else ""
    entry = known.get(content_hash, label)
    if not entry:
        return
    eps = entry.get("episodes") or []
    xa = next((e for e in eps if e.get("season") == ea[0] and e.get("episode") == ea[1]), None)
    xb = next((e for e in eps if e.get("season") == eb[0] and e.get("episode") == eb[1]), None)
    if xa and xb:
        for k in ("episode", "episode_last", "episode_title"):
            xa[k], xb[k] = xb.get(k), xa.get(k)
        known.put(content_hash, entry.get("label") or label, entry)
