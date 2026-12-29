"""Is this episode file really that episode? Its subtitles are read as text and held up against what
TMDB says happens in each episode of the season.

Each episode's summary (Danish and English) gives its telling words: names of guest characters,
places, things ("Halloween", "græskar"). A word found in many summaries (the main characters) or in
everyday speech says little, a word only one episode's summary has says a lot. The episode whose
words the subtitles hold best is the one in the file, if it stands clearly above the others."""

from __future__ import annotations

import json
import math
import re
import tempfile
import urllib.parse
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from discrip.logsetup import log

CONFIRMED, OTHER, UNSURE, UNREAD = "confirmed", "other", "unsure", "unread"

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
        if len(word) < 5:
            return self.counts.get(word, 0)
        i, n = bisect_left(self.keys, word), 0
        while i < len(self.keys) and self.keys[i].startswith(word):
            n += self.counts[self.keys[i]]
            i += 1
        return n

    def __bool__(self) -> bool:
        return sum(self.counts.values()) >= 100      # too few words read: nothing to go on


@dataclass
class Verdict:
    file: Path
    episode: int | None                    # the episode the file is named as
    result: str                            # CONFIRMED, OTHER, UNSURE or UNREAD
    best: int | None = None                # the episode its subtitles fit best
    scores: dict[int, float] = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)   # the telling words found, for the best one
    doubt: str = ""                        # why a "looks more like" isn't believed (sanity)

    def text(self, titles: dict[str, str] | None = None) -> str:
        name = (lambda n: f"E{n}" + (f" {titles[str(n)]}" if titles and titles.get(str(n)) else ""))
        ev = ", ".join(self.evidence[:6])
        if self.result == CONFIRMED:
            return f"{name(self.episode)}: confirmed ({ev})"
        if self.result == OTHER:
            return f"{name(self.episode)}: looks more like {name(self.best)} ({ev})"
        if self.result == UNREAD:
            return f"{self.file.name}: its subtitles couldn't be read"
        return f"{name(self.episode) if self.episode else self.file.name}: can't tell" + (
            f" (closest: {name(self.best)}" + (f", but {self.doubt}" if self.doubt else "") + ")" if self.best else "")


def weights(summaries: dict[int, str]) -> dict[int, dict[str, float]]:
    """{episode: {telling word: weight}}: a word in fewer summaries weighs more; one in a third or
    more of them (the main characters, the show's places) not at all."""
    kws = {ep: keywords(s) for ep, s in summaries.items()}
    df: dict[str, int] = {}
    for ks in kws.values():
        for k in ks:
            df[k] = df.get(k, 0) + 1
    n = max(1, len(kws))
    out = {}
    for ep, ks in kws.items():
        out[ep] = {k: math.log(n / df[k]) for k in ks if df[k] < max(2, n / 3)}
    return out


def score(spoken: Spoken, wts: dict[str, float], others: list[Spoken]) -> tuple[float, list[str]]:
    """How well the subtitles hold one episode's telling words: a word counts when it is said at
    least twice and clearly more often than in the other episodes' subtitles (`others`)."""
    total, found = 0.0, []
    for k, w in wts.items():
        c = spoken.count(k)
        if c < 2:
            continue
        bg = sum(o.count(k) for o in others) / len(others) if others else 0.0
        gain = min(3.0, math.log2(c / (1 + bg)))
        if gain > 0.5:
            total += w * gain
            found.append((w * gain, k))
    return total, [k for _, k in sorted(found, reverse=True)]


def judge(file: Path, episode: int | None, spoken: Spoken, wts: dict[int, dict[str, float]],
          others: list[Spoken], candidates: set[int] | None = None) -> Verdict:
    """Which episode the subtitles fit, and whether that is the one the file is named as.
    candidates: the episodes the files checked together are named as (a mix-up among them is the
    likely one); None = any episode of the season."""
    if not spoken:
        return Verdict(file, episode, UNREAD)
    scored = {ep: score(spoken, w, others) for ep, w in wts.items()}
    scores = {ep: round(s, 2) for ep, (s, _) in scored.items()}
    pool = [ep for ep in scores if candidates is None or ep in candidates or ep == episode]
    ranked = sorted(pool, key=lambda ep: -scores[ep])
    overall = max(scores, key=lambda ep: scores[ep]) if scores else None
    if not ranked:
        return Verdict(file, episode, UNSURE)
    best = ranked[0]
    second = scores[ranked[1]] if len(ranked) > 1 else 0.0
    own = scores.get(episode, 0.0) if episode is not None else 0.0

    def enough(ep) -> bool:                       # two telling words, or one said three times or more
        found = scored[ep][1]
        return len(found) >= 2 or bool(found) and spoken.count(found[0]) >= 3

    if best == episode and own >= MIN_SCORE and own >= 1.25 * second + 1 and enough(best):
        outside = overall is not None and overall != episode and scores[overall] >= 2 * own + 2
        if not outside:
            return Verdict(file, episode, CONFIRMED, best, scores, scored[best][1])
    if episode is not None:
        for ep in ([best] if best != episode else []) + ([overall] if overall not in (None, best, episode) else []):
            rivals = [scores[o] for o in set(ranked) | {overall} if o not in (ep, episode)]
            if scores[ep] >= 1.5 * MIN_SCORE and scores[ep] >= 1.5 * own + 2 and enough(ep)                     and all(scores[ep] >= 1.25 * r + 1 for r in rivals):
                return Verdict(file, episode, OTHER, ep, scores, scored[ep][1])
    near = best if scores[best] > 0 else None
    return Verdict(file, episode, UNSURE, near, scores, scored[best][1] if near else [])


MIN_SCORE = 4.0


# --- the pieces it needs ----------------------------------------------------------------------------

def summaries(api_key: str, tmdb_id: int, season: int, fetch: Callable | None = None) -> dict[int, str]:
    """{episode number: its TMDB summary in Danish and in English}. {} when TMDB can't be asked."""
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


def subtitle_text(mkvmerge, path: Path, langs: tuple[str, ...] = ("dan", "eng")) -> str:
    """The words of the file's subtitles: the first one in `langs` order that can be read (a text
    track as it is, a DVD track through Tesseract). '' when none can."""
    from discrip import proc, vobsub
    from discrip.subcheck import subtitle_tracks
    tracks = subtitle_tracks(mkvmerge, path)
    order = sorted(tracks, key=lambda t: (langs.index(t["properties"].get("language", ""))
                                          if t.get("properties", {}).get("language", "") in langs else 99))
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
                progress: Callable[[int, int, Path], None] | None = None,
                background: list[Path] = ()) -> list[Verdict]:
    """A verdict for each episode file of one season. Each file is weighed against the other files
    (and `background`: more episodes of the show, to compare with but not judged)."""
    wts = weights(summaries_)
    spoken = []
    for i, f in enumerate(files):
        if progress:
            progress(i, len(files), f)
        spoken.append(Spoken(read(f)))
    extra = [s for s in (Spoken(read(b)) for b in background if b not in files) if s]
    named = {se[1] for se in map(episode_of, files) if se}
    candidates = named if len(named) >= 2 else None
    out = []
    for i, (f, s) in enumerate(zip(files, spoken)):
        others = [o for j, o in enumerate(spoken) if j != i and o] + extra
        se = episode_of(f)
        out.append(judge(f, se[1] if se else None, s, wts, others, candidates))
    return out


def swaps(verdicts: list[Verdict]) -> list[tuple[Verdict, Verdict]]:
    """Pairs of files that hold each other's episode: one clearly fits the other's episode, and the
    other fits the first one's best (even if not clearly)."""
    return [(c[0], c[1]) for c in fixes(verdicts) if len(c) == 2]


def fixes(verdicts: list[Verdict]) -> list[list[Verdict]]:
    """Files whose names go round: each holds the next one's episode, the last the first one's
    ([E7, E8]: a swap; [E13, E14, E15]: E13 holds E14, E14 holds E15, E15 holds E13). Every one
    clearly fits its next one's episode, but one of them may just lean that way. Smallest episode first."""
    by_ep = {v.episode: v for v in verdicts if v.episode is not None}
    out, seen = [], set()
    for start in verdicts:
        if start.result != OTHER or start.episode in seen:
            continue
        ring, v = [start], by_ep.get(start.best)
        while v is not None and v is not start and v not in ring and v.best is not None \
                and v.result in (OTHER, UNSURE):
            ring.append(v)
            v = by_ep.get(v.best)
        if v is start and len(ring) >= 2 and sum(r.result == UNSURE for r in ring) <= 1:
            k = ring.index(min(ring, key=lambda r: r.episode))
            ring = ring[k:] + ring[:k]
            seen |= {r.episode for r in ring}
            out.append(ring)
    return out


def sanity(verdicts: list[Verdict], discs: list[list[int]] = (), runtimes: list[int] = (),
           lengths: dict[Path, int] | None = None) -> None:
    """A "looks more like" the disc or the length speaks against is not believed (it becomes can't
    tell, saying why): the episode it points to is on another disc, more than one step from this
    disc's episodes (a mix-up across discs happens at their border: E8 and E9); or its length on
    TMDB is 3 minutes or more further from the file's than the file's own episode's."""
    lengths = lengths or {}
    run = lambda n: runtimes[n - 1] if n and 0 < n <= len(runtimes) else 0     # noqa: E731
    for v in verdicts:
        if v.result != OTHER or v.episode is None or v.best is None:
            continue
        doubt = ""
        disc = next((d for d in discs if v.episode in d), None)
        if disc and not min(disc) - 1 <= v.best <= max(disc) + 1:
            doubt = f"E{v.best} is on another disc (this one holds E{min(disc)}-E{max(disc)})"
        elif v.file in lengths and run(v.best) and run(v.episode):
            have = lengths[v.file] / 60
            if abs(have - run(v.best)) >= abs(have - run(v.episode)) + 3:
                doubt = f"E{v.best} runs {run(v.best)} min (TMDB) and this file {have:.0f}"
        if doubt:
            v.result, v.doubt = UNSURE, doubt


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


def cached_reader(cfg, mkvmerge) -> Callable[[Path], str]:
    """subtitle_text, kept in DiscRip's cache per file (and its size and time), so a file is read once."""
    import hashlib
    folder = Path(cfg.cache_dir) / "epcheck"

    def read(path: Path) -> str:
        try:
            st = path.stat()
        except OSError:
            return ""
        key = hashlib.sha1(f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:20]
        hit = folder / f"{key}.txt"
        if hit.exists():
            return hit.read_text(encoding="utf-8")
        log.info("Reading the subtitles of %s as text, to check which episode it is", path.name)
        text = subtitle_text(mkvmerge, path)
        if text.strip():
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
          lengths: dict[Path, int] | None = None) -> tuple[list[Verdict], dict[str, str]]:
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
    summ = summaries(cfg.tmdb.api_key, found.tmdb_id, season, fetch)
    if not summ:
        raise ValueError(f"TMDB has no episode summaries for season {season}")
    summ = for_the_discs(summ, found.titles)
    titles = found.titles or {str(k): v.split("\n")[0] for k, v in summ.items()}
    rest = [p for p in season_files(folder, season) if p not in files]
    base = cached_reader(cfg, tools.mkvmerge)
    read = (lambda f: base(sources.get(f, f))) if sources else base
    verdicts = check_files(files, summ, read, progress, rest)
    sanity(verdicts, found.discs, found.runtimes, lengths)      # the disc and the length have a say too
    return verdicts, titles


def after_rip(cfg, tools, queue, disc_key: str) -> None:
    """Right after a series disc is ripped: check its episodes by the ripped files' subtitles, and
    give two that hold each other's episode each other's names (before they are encoded, so they come
    out right; one already encoded is renamed). Never raises."""
    from discrip import jobqueue, vobsub
    if not getattr(cfg.behavior, "check_episodes", True) or not disc_key:
        return
    if vobsub.find_tesseract() is None or not cfg.tmdb.api_key:
        return
    with queue._lock:
        jobs = [j for j in queue.jobs if j.disc_key == disc_key and j.kind == "episode"
                and j.status != jobqueue.FAILED and not j.review and episode_of(Path(j.dst))]
    if len(jobs) < 2:
        return
    names = [Path(j.dst) for j in jobs]
    # an encoded one is read in the library: its ripped file was deleted, and a later title may have its old name
    sources = {Path(j.dst): Path(j.src) for j in jobs
               if not (j.status == jobqueue.DONE and j.delete_raw) and Path(j.src).is_file()}
    try:
        verdicts, titles = check(cfg, tools, names, sources=sources,
                                 lengths={Path(j.dst): j.expected_duration for j in jobs if j.expected_duration})
    except Exception as exc:  # noqa: BLE001 - only a check
        log.info("Couldn't check which episodes the disc's titles are: %s", exc)
        return
    by_name = {Path(j.dst): j for j in jobs}
    for v in verdicts:
        log.info("Episode check: %s", v.text(titles))
    swapped = set()
    for ring in fixes(verdicts):
        ring_jobs = [by_name.get(v.file) for v in ring]
        if None in ring_jobs:
            continue
        names_ = " and ".join(v.file.name for v in ring) if len(ring) == 2 else ", ".join(v.file.name for v in ring)
        try:
            rotate_jobs(queue, ring_jobs, cfg.state_dir)
        except OSError as exc:
            log.warning("%s hold each other's episodes, but their names couldn't be changed: %s", names_, exc)
            continue
        swapped |= {v.file for v in ring}
        log.warning("%s held each other's episode%s (their subtitles say so): their names are %s", names_,
                    "" if len(ring) == 2 else "s", "swapped" if len(ring) == 2 else "moved round")
    for v in verdicts:
        if v.result == OTHER and v.file not in swapped and v.file in by_name:
            queue.update(by_name[v.file],
                         flag=f"Its subtitles look like {v.text(titles).split('looks more like ')[1]} "
                              f"(right-click → Check episodes… to see the whole season and fix it)")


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
        tmp = da.with_name(da.name + ".swapping")
        if tmp.exists() or not da.exists() or not db.exists():
            raise OSError("one of the files is gone, or a half-done swap is in the way")
        da.rename(tmp)
        try:
            db.rename(da)
        except OSError:
            tmp.rename(da)
            raise
        tmp.rename(db)
    elif done_a or done_b:
        src, dst = (da, db) if done_a else (db, da)
        if dst.exists():
            raise OSError(f"{dst.name} is in the way")
        src.rename(dst)
    la, ta = ja.label, ja.title_tag
    queue.update(ja, dst=str(db), label=jb.label, title_tag=jb.title_tag, flag="")
    queue.update(jb, dst=str(da), label=la, title_tag=ta, flag="")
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
    tmp = a.with_name(a.name + ".swapping")
    if tmp.exists() or not a.exists() or not b.exists():
        raise OSError("one of the files is gone, or a half-done swap is in the way")
    a.rename(tmp)
    try:
        b.rename(a)
    except OSError:
        tmp.rename(a)
        raise
    tmp.rename(b)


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
