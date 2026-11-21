"""Blu-ray titles that hold several episodes, and cutting them apart.

Some series discs (e.g. Evangelion on Blu-ray) have no title per episode: all episodes sit one
after another in a single playlist, each in its own clip (00000.m2ts, 00001.m2ts, ...). The
playlist file (BDMV/PLAYLIST/xxxxx.mpls) says exactly where each clip starts, so such a title is
ripped once and cut at those points with mkvmerge. A clip always starts on a clean frame, so the
cuts lose nothing.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from pathlib import Path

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


# --------------------------------------------------------------------------- cutting

def _ts(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    return f"{ms // 3600000:02d}:{ms % 3600000 // 60000:02d}:{ms % 60000 // 1000:02d}.{ms % 1000:03d}"


def split_command(mkvmerge: Tool, src: Path, parts: list[TitlePart], out: Path) -> list[str]:
    ranges = ",".join(f"{_ts(p.start)}-{_ts(p.end) if p.end is not None else ''}" for p in parts)
    return mkvmerge.cmd("-o", out, "--split", f"parts:{ranges}", src)


def split_title(mkvmerge: Tool | None, src: Path, parts: list[TitlePart]) -> dict[int, Path]:
    """Cut src into one file per piece (in the same folder). Returns {piece id: file}."""
    if mkvmerge is None:
        raise SplitError("cutting a title into episodes needs mkvmerge (MKVToolNix); install it or untick the "
                         "pieces")
    parts = sorted(parts, key=lambda p: p.start)
    out = src.with_name(f"{src.stem}-part.mkv")
    for old in src.parent.glob(f"{out.stem}-*.mkv"):
        old.unlink()
    log.info("Cutting %s into %d episode file(s)", src.name, len(parts))
    r = proc.capture(split_command(mkvmerge, src, parts, out))
    if r.returncode >= 2:                       # mkvmerge: 1 = warnings, 2 = error
        detail = (r.stdout or r.stderr or "").strip().splitlines()[-3:]
        raise SplitError(f"mkvmerge couldn't cut {src.name} (exit code {r.returncode}): " + " / ".join(detail))
    files = sorted(src.parent.glob(f"{out.stem}-*.mkv"))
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
    return result
