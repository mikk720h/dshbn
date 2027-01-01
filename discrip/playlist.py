"""Titles that hold several episodes, and cutting them apart.

Some series discs (e.g. Evangelion on Blu-ray) have no title per episode: all episodes sit one
after another in a single title. Such a title is ripped once and cut with mkvmerge:

* Blu-ray (mounted): each episode is its own clip (00000.m2ts, 00001.m2ts, ...) and the playlist
  file (BDMV/PLAYLIST/xxxxx.mpls) says exactly where each starts. A clip always starts on a clean
  frame, so the cuts lose nothing.
* DVD (or a Blu-ray whose playlist can't be read), when TheDiscDB says how many episodes the title
  holds: every episode starts on a chapter, so after the rip the cut points are the chapters
  closest to where the episode boundaries should be (read with mkvextract). When no chapter is
  close enough nothing is cut and the rip is kept.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from pathlib import Path

import os
import tempfile

from discrip import proc
from discrip.logsetup import log
from discrip.robot import (AP_CHAPTER_COUNT, AP_DISK_SIZE_BYTES, AP_DURATION, AP_SEGMENTS_COUNT, AP_SEGMENTS_MAP,
                           AP_SOURCE_FILE, DiscInfo, Title)
from discrip.tools import Tool

MPLS_TICKS = 45000          # playlist times are in 45 kHz ticks
PART_ID_BASE = 10000        # ids of the pieces: 10000 + title id * 100 + piece number


class SplitError(Exception):
    pass


@dataclass
class Clip:
    name: str               # "00003" (BDMV/STREAM/00003.m2ts)
    start: float            # seconds from the start of the title
    duration: float

    @property
    def number(self) -> int:
        return int(self.name) if self.name.isdigit() else -1


def parse_mpls(data: bytes) -> list[Clip]:
    """The play items of an .mpls playlist, in play order."""
    if data[:4] != b"MPLS" or len(data) < 20:
        raise ValueError("not a Blu-ray playlist")
    pos = struct.unpack(">I", data[8:12])[0] + 6       # PlayList(): length (4) + reserved (2)
    count = struct.unpack(">H", data[pos:pos + 2])[0]
    pos += 4                                            # number of PlayItems (2) + SubPaths (2)
    clips, at = [], 0.0
    for _ in range(count):
        length = struct.unpack(">H", data[pos:pos + 2])[0]
        item = data[pos + 2:pos + 2 + length]
        if len(item) < 20:
            raise ValueError("truncated playlist")
        t_in, t_out = struct.unpack(">II", item[12:20])
        dur = max(0, t_out - t_in) / MPLS_TICKS
        clips.append(Clip(item[0:5].decode("ascii", "replace"), at, dur))
        at += dur
        pos += 2 + length
    return clips


def read_clips(mount: Path, title: Title) -> list[Clip] | None:
    """Clips of a title's playlist on the mounted disc, or None (not a Blu-ray playlist, can't read,
    or the playlist doesn't match what MakeMKV reported)."""
    m = re.fullmatch(r"(\d{5})\.mpls", title.source_file or "", re.I)
    if not m or mount is None:
        return None
    bdmv = next((p for p in Path(mount).iterdir() if p.name.upper() == "BDMV"), None) if Path(mount).is_dir() else None
    playlist_dir = next((p for p in bdmv.iterdir() if p.name.upper() == "PLAYLIST"), None) if bdmv else None
    path = next((p for p in playlist_dir.iterdir() if p.name.lower() == title.source_file.lower()), None) \
        if playlist_dir else None
    if path is None:
        return None
    try:
        clips = parse_mpls(path.read_bytes())
    except (OSError, ValueError, struct.error) as exc:
        log.debug("can't read %s: %s", path, exc)
        return None
    if title.segments and [c.number for c in clips] != title.segments:
        log.debug("%s: clips %s don't match MakeMKV's segments %s", path.name, [c.name for c in clips], title.segments)
        return None
    if abs(sum(c.duration for c in clips) - title.duration) > 5:
        log.debug("%s: clips add up to %.0f s, MakeMKV says %d s", path.name, sum(c.duration for c in clips),
                  title.duration)
        return None
    return clips


# --------------------------------------------------------------------------- pieces of a title

@dataclass
class TitlePart(Title):
    """One clip of a title, shown and planned like a title of its own."""
    parent_id: int = -1
    index: int = 0              # piece number within the parent (0-based)
    start: float = 0.0          # seconds into the parent title
    end: float | None = None    # None = to the end of the parent
    clip: str = ""
    by_chapters: bool = False   # start/end are estimates until the rip's chapters are read
    by_theme: bool = False      # too few chapter marks: cut where the opening music says (theme.py)
    by_you: bool = False        # split in the episode review: cut at the marks nearest the even split, any length


def _hms(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def make_parts(title: Title, clips: list[Clip]) -> list[TitlePart]:
    total = sum(c.duration for c in clips) or 1
    parts = []
    for i, c in enumerate(clips):
        attrs = dict(title.attrs)
        attrs.update({AP_DURATION: _hms(c.duration), AP_SOURCE_FILE: f"{title.source_file}:{c.name}.m2ts",
                      AP_SEGMENTS_MAP: str(c.number), AP_SEGMENTS_COUNT: "1", AP_CHAPTER_COUNT: "0",
                      AP_DISK_SIZE_BYTES: str(int(title.size_bytes * c.duration / total))})
        last = i == len(clips) - 1
        parts.append(TitlePart(PART_ID_BASE + title.id * 100 + i, attrs, title.streams, parent_id=title.id, index=i,
                               start=c.start, end=None if last else c.start + c.duration, clip=c.name))
    return parts


def splittable(info: DiscInfo, clips: dict[int, list[Clip]], min_episode: int, max_episode: int) \
        -> dict[int, list[TitlePart]]:
    """{title id: its pieces} for titles holding >= 2 episode-length clips that no other title offers
    on its own (when they do, the title is an ordinary 'play all' and the episode titles are used)."""
    out = {}
    for t in info.titles:
        cl = clips.get(t.id) or []
        episode_clips = {c.number for c in cl if min_episode <= c.duration <= max_episode}
        if len(episode_clips) < 2:
            continue
        separate = [o for o in info.titles if o.id != t.id and o.duration >= min_episode
                    and o.segments and set(o.segments) <= episode_clips]
        if separate:
            continue
        out[t.id] = make_parts(t, cl)
    return out


def disc_clips(mount: Path | None, info: DiscInfo) -> dict[int, list[Clip]]:
    """Clips of every multi-clip title on a mounted Blu-ray."""
    if mount is None:
        return {}
    out = {}
    for t in info.titles:
        if len(t.segments) >= 2 or t.segment_count >= 2:
            cl = read_clips(mount, t)
            if cl and len(cl) >= 2:
                out[t.id] = cl
    return out


# --------------------------------------------------------------------------- pieces by chapter (DVD)

CHAPTER_TOLERANCE = 0.2      # a cut may sit at most 20% of an average episode away from its estimate


def chapter_parts(title: Title, count: int) -> list[TitlePart]:
    """`count` equal pieces of a title, to be moved onto chapter marks after the rip."""
    each = title.duration / count
    parts = []
    for i in range(count):
        attrs = dict(title.attrs)
        attrs.update({AP_DURATION: _hms(each), AP_SOURCE_FILE: f"{title.source_file or 'title'}#episode{i + 1}",
                      AP_SEGMENTS_COUNT: "1", AP_CHAPTER_COUNT: "0",
                      AP_DISK_SIZE_BYTES: str(int(title.size_bytes / count))})
        attrs.pop(AP_SEGMENTS_MAP, None)
        attrs.pop(10_001, None)         # dvdifo.FULL_LENGTH: the parent's, not the piece's
        parts.append(TitlePart(PART_ID_BASE + title.id * 100 + i, attrs, title.streams, parent_id=title.id, index=i,
                               start=i * each, end=None if i == count - 1 else (i + 1) * each,
                               clip=f"ep{i + 1}", by_chapters=True))
    return parts


def mkvextract_tool(mkvmerge: Tool) -> Tool:
    """mkvextract sits next to mkvmerge (same MKVToolNix install)."""
    from discrip.tracknames import mkvtoolnix_tool
    return mkvtoolnix_tool(mkvmerge, "mkvextract")


def parse_simple_chapters(text: str) -> list[float]:
    """Start times (seconds) from mkvextract's --simple format: CHAPTER01=00:12:34.567."""
    out = []
    for line in text.splitlines():
        m = re.fullmatch(r"\s*CHAPTER\d+=(\d+):(\d+):(\d+(?:\.\d+)?)\s*", line)
        if m:
            out.append(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)))
    return sorted(set(out))


def read_chapters(mkvmerge: Tool, src: Path) -> list[float]:
    with tempfile.TemporaryDirectory(prefix="discrip-") as tmp:
        out = Path(tmp) / "chapters.txt"
        r = proc.capture(mkvextract_tool(mkvmerge).cmd(src, "chapters", "--simple", out))
        if r.returncode >= 2 or not out.exists():
            raise SplitError(f"mkvextract couldn't read the chapters of {src.name}: "
                             + " / ".join((r.stdout or r.stderr or "").strip().splitlines()[-2:]))
        return parse_simple_chapters(out.read_text(encoding="utf-8", errors="replace"))


# --------------------------------------------------------------------------- empty / mislabelled subtitles (DVD)

EMPTY_SUBS_PER_HOUR = 20       # fewer lines than this per hour of video (at least 5): an empty subtitle track


@dataclass
class SubTrack:
    id: int            # mkvmerge track id
    lang: str          # ISO 639-2 as tagged on the disc
    lines: int         # subtitle packets (one per line shown; for VobSub one per picture)
    codec: str = ""    # mkvmerge's codec name, e.g. "VobSub"
    number: int = 0    # 1-based among the file's subtitle tracks (what VLC and HandBrake count)
    sample: float | None = None    # seconds into the file where this track shows a line (to look at it)


NONE_OF_THEM = -1      # answer to "which track holds the English subtitles?": none of these


_COUNTED: dict[tuple, list[SubTrack] | None] = {}


def count_subtitles(mkvmerge: Tool, src: Path) -> list[SubTrack] | None:
    """Every subtitle track of src with its number of lines; None when they can't be counted.
    A finished encode is counted by its index, in a moment. Otherwise the whole file is read once; asking again about the same, unchanged file costs nothing (a DVD
    title is counted for empty tracks and for mislabelled ones: one pass serves both)."""
    import json
    try:
        st = Path(src).stat()
        key = (str(Path(src).resolve()), st.st_size, st.st_mtime_ns)
    except OSError:
        key = None
    if key is not None and key in _COUNTED:
        return _COUNTED[key]
    r = proc.capture(mkvmerge.cmd("-J", src))
    info = json.loads(r.stdout or "{}")
    tracks = [t for t in info.get("tracks") or [] if t.get("type") == "subtitles"]
    subs = [(t["id"], (t.get("properties") or {}).get("language") or "und", t.get("codec") or "") for t in tracks]
    from discrip import mkvsubs
    numbers = [(t.get("properties") or {}).get("number") for t in tracks]
    listed = mkvsubs.times(Path(src), numbers) if numbers and all(numbers) else None
    result: list[SubTrack] | None = []
    if listed:
        result = [SubTrack(tid, lang, len(at), codec, n, at[len(at) // 10])
                  for n, ((tid, lang, codec), at) in enumerate(zip(subs, (listed[i] for i in numbers)), 1)]
    elif subs:
        with tempfile.TemporaryDirectory(prefix="discrip-") as tmp:
            outs = {tid: Path(tmp) / f"t{tid}.txt" for tid, _, _ in subs}
            r = proc.capture(mkvextract_tool(mkvmerge).cmd(src, "timestamps_v2",
                                                           *[f"{tid}:{p}" for tid, p in outs.items()]))
            if r.returncode >= 2 or not all(p.exists() for p in outs.values()):
                result = None
            else:
                result = []
                for n, (tid, lang, codec) in enumerate(subs, 1):
                    text = outs[tid].read_text(encoding="utf-8", errors="replace")
                    stamps = [x for x in text.splitlines() if x.strip() and not x.startswith("#")]
                    sample = None
                    if stamps:
                        try:
                            sample = float(stamps[len(stamps) // 10]) / 1000     # a tenth in: past the opening
                        except ValueError:
                            pass
                    result.append(SubTrack(tid, lang, len(stamps), codec, n, sample))
    if key is not None:
        if len(_COUNTED) > 16:
            _COUNTED.clear()
        _COUNTED[key] = result
    return result


def subtitle_tracks(mkvmerge: Tool, src: Path) -> list[SubTrack]:
    """Every subtitle track of src, not counted (lines = -1)."""
    import json
    info = json.loads(proc.capture(mkvmerge.cmd("-J", src)).stdout or "{}")
    subs = [t for t in info.get("tracks") or [] if t.get("type") == "subtitles"]
    return [SubTrack(t["id"], (t.get("properties") or {}).get("language") or "und", -1, t.get("codec") or "", n)
            for n, t in enumerate(subs, 1)]


def subtitle_lines(mkvmerge: Tool, src: Path) -> list[SubTrack]:
    """Every subtitle track of src with its number of lines ([] when they can't be counted:
    never treat that as "empty")."""
    return count_subtitles(mkvmerge, src) or []


def subtitle_fixes(subs: list[SubTrack], own: list[str], hours: float, wanted: list[str] | None = None,
                   keep_untagged: bool = True, choose=None,
                   confirmed: set[int] = frozenset()) -> tuple[list[int], dict[int, str]]:
    """(subtitle track ids to keep, {track id: new language}) for a DVD whose subtitle tracks are
    empty or tagged with the wrong language. `own`: the languages from Settings, in order.

    One Piece S1: the track tagged English holds 2 lines, the one tagged Japanese holds the real
    English subtitles (290 lines an episode). Empty tracks are dropped. When every track of one of
    your languages is empty and exactly one track with lines is left that is not one of your
    languages, that is the subtitle the disc meant: it is kept, tagged with your language (a full
    Danish track is never re-tagged English). Nothing changes when no track is empty.

    wanted: when every subtitle track of the disc was ripped (to find a mislabelled one), the
    languages to keep: yours plus this disc's one-time extras. The other tracks are dropped.
    A track that couldn't be counted (lines < 0) is never taken for empty. A track in one of the
    extras is what you asked for, so it is never taken for a mislabelled one by itself.

    When the line counts can't tell (two foreign tracks with lines, or the only one is in an
    extra language: is the "Japanese" track Japanese, or the English?), choose(lang, candidates)
    is asked: it returns the track id that holds `lang`, NONE_OF_THEM, or None when nobody can
    answer; then the candidates are kept as they are tagged, so nothing is thrown away.
    confirmed: tracks whose language was read from their text (sublang): never a candidate."""
    from discrip.verify import norm_lang
    asked = {norm_lang(c) for c in (wanted or []) if c not in own}
    floor = max(5, EMPTY_SUBS_PER_HOUR * hours)
    full = [s for s in subs if s.lines >= floor or s.lines < 0]
    relabel: dict[int, str] = {}
    unsure: set[int] = set()                 # unanswered: kept as tagged
    if len(full) == len(subs) or not full:
        kept = list(subs)                    # nothing empty, or everything "empty" (a disc without dialogue?)
    else:
        kept = full
        for lang in own:
            mine = [s for s in subs if s.lang == lang]
            if not mine or any(s in full for s in mine):
                continue                     # not on the disc, or it has a real track
            candidates = [s for s in full if s.id not in relabel and s.lang not in own and s.id not in confirmed]
            spare = [s for s in candidates if norm_lang(s.lang) not in asked]
            if len(spare) == 1:
                relabel[spare[0].id] = lang
                continue
            if not candidates:
                continue
            answer = choose(lang, candidates) if choose else None
            if answer is None:
                unsure.update(s.id for s in candidates)
            elif answer != NONE_OF_THEM and any(s.id == answer for s in candidates):
                relabel[answer] = lang
    if wanted is not None:
        want = {norm_lang(c) for c in wanted}
        kept = [s for s in kept if s.id in relabel or s.id in unsure or norm_lang(s.lang) in want
                or (keep_untagged and norm_lang(s.lang) in ("", "und"))]
    return [s.id for s in kept], relabel


def chapter_cuts(chapters: list[float], total: float, count: int, min_episode: int, max_episode: int)         -> list[float] | None:
    """The chapter marks to cut at for `count` episodes, or None when they don't line up."""
    each = total / count
    # a chapter mark per episode and no more (Murder Drones: 8 chapters, 8 episodes of 19-29 min):
    # every mark is a cut, however uneven the episodes
    marks = sorted(c for c in chapters if min_episode * 0.5 < c < total - min_episode * 0.5)
    if len(marks) == count - 1:
        lengths = [b - a for a, b in zip([0.0] + marks, marks + [total])]
        if all(min_episode <= n <= max_episode for n in lengths):
            return marks
    cuts, prev = [], 0.0
    for k in range(1, count):
        target = k * each
        candidates = [c for c in chapters if prev + min_episode * 0.5 < c < total - min_episode * 0.5]
        if not candidates:
            return None
        best = min(candidates, key=lambda c: abs(c - target))
        if abs(best - target) > CHAPTER_TOLERANCE * each or best <= prev:
            return None
        cuts.append(best)
        prev = best
    lengths = [b - a for a, b in zip([0.0] + cuts, cuts + [total])]
    if any(not (min_episode <= n <= max_episode) for n in lengths):
        return None
    return cuts


def nearest_cuts(chapters: list[float], total: float, count: int) -> list[float] | None:
    """For a split you asked for: the chapter mark nearest each even cut, however uneven the episodes
    come out; None when there aren't enough marks inside the title."""
    marks = sorted(c for c in chapters if 30 < c < total - 30)
    cuts, prev = [], 0.0
    for k in range(1, count):
        later = [c for c in marks if c > prev]
        if len(later) < count - k:
            return None
        best = min(later[:len(later) - (count - k - 1)], key=lambda c: abs(c - k * total / count))
        cuts.append(best)
        prev = best
    return cuts


def set_bounds(pieces: list[TitlePart], cuts: list[float], total: float) -> None:
    """Piece 1 starts at 0, the others at the cuts; the last one runs to the end."""
    bounds = [0.0, *cuts, None]
    for p, a, b in zip(pieces, bounds, bounds[1:]):
        p.start, p.end = a, b
        p.attrs[AP_DURATION] = _hms((b if b is not None else total) - a)


def place_on_chapters(parts: list[TitlePart], mkvmerge: Tool | None, src: Path, total: float,
                      min_episode: int, max_episode: int) -> None:
    """Move chapter-based pieces onto the rip's real chapter marks (all pieces of one title)."""
    if mkvmerge is None:
        raise SplitError("cutting a title into episodes needs MKVToolNix (mkvmerge + mkvextract)")
    pieces = sorted(parts, key=lambda p: p.index)
    count = len(pieces)
    chapters = read_chapters(mkvmerge, src)
    if all(p.by_you for p in pieces):
        cuts = nearest_cuts(chapters, total, count)
    else:
        cuts = chapter_cuts(chapters, total, count, min_episode, max_episode)
    if cuts is None:
        raise SplitError(f"{src.name}: the chapters ({len(chapters)}) don't line up with {count} episodes, so "
                         f"nothing was cut. The rip is kept; cut it yourself or rip the title as one file.")
    set_bounds(pieces, cuts, total)
    log.info("%s: episodes start at %s", src.name, ", ".join(_ts(c)[:8] for c in [0.0] + cuts))


# --------------------------------------------------------------------------- cutting

def _ts(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    return f"{ms // 3600000:02d}:{ms % 3600000 // 60000:02d}:{ms % 60000 // 1000:02d}.{ms % 1000:03d}"


def split_command(mkvmerge: Tool, src: Path, parts: list[TitlePart], out: Path,
                  subtitles: tuple[list[int], dict[int, str]] | None = None) -> list[str]:
    """subtitles: (track ids to keep, {track id: language}) from subtitle_fixes, or None."""
    ranges = ",".join(f"{_ts(p.start)}-{_ts(p.end) if p.end is not None else ''}" for p in parts)
    opts: list[str] = []
    if subtitles is not None:
        keep, relabel = subtitles
        opts += ["--subtitle-tracks", ",".join(map(str, keep))] if keep else ["--no-subtitles"]
        for tid, lang in relabel.items():
            opts += ["--language", f"{tid}:{lang}"]
    return mkvmerge.cmd("-o", out, "--split", f"parts:{ranges}", *opts, src)


_PROGRESS = re.compile(r"Progress:\s*(\d+)%")


def split_title(mkvmerge: Tool | None, src: Path, parts: list[TitlePart],
                subtitles: tuple[list[int], dict[int, str]] | None = None,
                on_progress=None, what: str = "episode", names: dict[int, str] | None = None) -> dict[int, Path]:
    """Cut src into one file per piece (in the same folder). Returns {piece id: file}.
    on_progress(fraction, status): mkvmerge's progress, for the rip bar. what/names: what the
    pieces are ("film": two films in one playlist) and their names, for the log and the bar."""
    if mkvmerge is None:
        raise SplitError(f"cutting a title into {what}s needs mkvmerge (MKVToolNix); install it or untick the "
                         "pieces")
    parts = sorted(parts, key=lambda p: p.start)
    out = src.with_name(f"{src.stem}-part.mkv")
    for old in src.parent.glob(f"{out.stem}-*.mkv"):
        old.unlink()
    status = f"Cutting {src.name} into {len(parts)} {what}{'s' if len(parts) != 1 else ''}"
    from discrip.progress import fmt_duration
    listed = [f"{(names or {}).get(p.id) or f'{what} {i}'} ({fmt_duration(p.duration)})"
              for i, p in enumerate(parts, 1)]
    log.info("%s: %s", status, ", ".join(listed))
    lines: list[str] = []

    def on_line(line: str) -> None:
        lines.append(line)
        m = _PROGRESS.search(line)
        if m and on_progress:
            on_progress(min(int(m.group(1)), 100) / 100, status)

    if on_progress:
        on_progress(0.0, status)
    from discrip import diskturn
    with diskturn.first():
        rc = proc.stream(split_command(mkvmerge, src, parts, out, subtitles), on_line, split_cr=True, check=False)
    if rc != 0 and rc != 1:                     # mkvmerge: 1 = warnings, 2 = error; stopped = other
        for f in [*src.parent.glob(f"{out.stem}-*.mkv"), out]:
            f.unlink(missing_ok=True)           # half-written pieces; the full rip stays
        detail = [x for x in lines if x.strip()][-3:]
        raise SplitError(f"mkvmerge couldn't cut {src.name} (exit code {rc}): " + " / ".join(detail))
    files = sorted(src.parent.glob(f"{out.stem}-*.mkv"))
    if not files and len(parts) == 1 and out.is_file():
        files = [out]                           # one piece that is the whole title: mkvmerge doesn't number it
    if len(files) != len(parts):
        raise SplitError(f"mkvmerge made {len(files)} file(s) from {src.name}, expected {len(parts)}")
    result = {}
    for p, f in zip(parts, files):
        named = src.with_name(f"{src.stem}-{p.clip or p.index}.mkv")
        f.replace(named)
        side = Path(str(f) + ".tracks.json")              # test stubs keep their track list next to the file
        if side.exists():
            side.replace(Path(str(named) + ".tracks.json"))
        result[p.id] = named
    own_chapters(mkvmerge, src, [(p, result[p.id]) for p in parts])
    return result


FIRST_MARK, LAST_MARK = 5.0, 10.0         # seconds: a mark this close to a piece's start or end isn't a chapter of it


def piece_chapters(marks: list[float], start: float, end: float | None) -> list[float]:
    """The chapter marks of one piece, counted from its own start; the first is always at 0."""
    return [0.0, *(m - start for m in sorted(marks)
                   if m > start + FIRST_MARK and (end is None or m < end - LAST_MARK))]


def own_chapters(mkvmerge: Tool, src: Path, pieces: list[tuple[TitlePart, Path]]) -> None:
    """Each piece starts at chapter 1, with its own marks: mkvmerge leaves the whole title's numbers in
    ("Chapter 07") and drops the mark at a piece's start. Never stops a rip."""
    from discrip.tracknames import mkvtoolnix_tool
    try:
        marks = read_chapters(mkvmerge, src)
        if not marks:
            return
        with tempfile.TemporaryDirectory(prefix="discrip-chapters-") as tmp:
            for p, path in pieces:
                listed = Path(tmp) / f"{p.index}.txt"
                listed.write_text("".join(f"CHAPTER{n:02d}={_ts(at)}\nCHAPTER{n:02d}NAME=Chapter {n}\n" for n, at in
                                          enumerate(piece_chapters(marks, p.start, p.end), 1)), encoding="utf-8")
                r = proc.capture(mkvtoolnix_tool(mkvmerge, "mkvpropedit").cmd(path, "--chapters", listed))
                if r.returncode >= 2:
                    log.info("The chapters of %s stay as they are: %s", path.name, (r.stdout or "").strip()[-200:])
    except (SplitError, OSError, ValueError) as exc:
        log.info("The chapters of the pieces stay as they are: %s", exc)
