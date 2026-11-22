"""Video files you already have (old rips, downloads) put in the encode queue: as a movie
(Movies/Name (Year)/Name (Year).ext) or as an episode (TV/Show/Season 01/Show - S01E02 - Title.ext)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from discrip.jobqueue import Job
from discrip.naming import clean_label, movie_name, movie_path, safe_name

VIDEO_EXTS = {".mkv", ".mp4", ".m4v", ".m2ts", ".mts", ".ts", ".avi", ".mov", ".vob", ".wmv", ".webm", ".mpg",
              ".mpeg"}
EPISODE_RE = re.compile(r"(?i)\bS(\d{1,2})[ ._-]?E(\d{1,3})(?:[ ._-]?-?E(\d{1,3}))?\b")
NAMED_EPISODE_RE = re.compile(r"^(?P<show>.+?)\s*-\s*S(?P<s>\d{1,2})E(?P<e>\d{1,3})(?:-E(?P<e2>\d{1,3}))?\b")


@dataclass
class FileEntry:
    path: Path
    kind: str = "movie"         # movie | episode
    name: str = ""              # "Alien (1979)" or "Show - S01E02 - Title"
    disc: str = "bluray"        # bluray | dvd: which HandBrake preset


def find_videos(paths) -> list[Path]:
    """The video files among `paths`; folders are searched with their subfolders. Half-written
    files (.incomplete.) are skipped."""
    out: list[Path] = []
    for p in map(Path, paths):
        found = [p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else []
        for f in found:
            if f.suffix.lower() in VIDEO_EXTS and ".incomplete." not in f.name and f not in out:
                out.append(f)
    return out


JUNK_RE = re.compile(r"(?i)[ ._\[(-]+(?:2160p|1080p|720p|576p|480p|4k|uhd|bluray|blu-ray|bdrip|brrip|remux|"
                     r"web-?dl|webrip|hdtv|dvdrip|x26[45]|h\.?26[45]|hevc|avc|aac|ac3|dts|truehd|atmos|10bit)(?![a-z]).*$")
YEAR_RE = re.compile(r"^(?P<title>.+?)[ ._\[(]+(?P<year>(?:19|20)\d{2})(?:[ ._\])]|$)")


def _clean(text: str) -> str:
    """'The.Matrix.1999.1080p.BluRay' -> 'The Matrix (1999)', 'ALIEN_t00' -> 'Alien'."""
    text = re.sub(r"[_ ]t\d{2,3}$", "", text)            # MakeMKV's _t00
    text = JUNK_RE.sub("", text)
    m = YEAR_RE.match(text)
    if m:
        return f"{clean_label(m.group('title'))} ({m.group('year')})"
    return clean_label(text)


def guess(path: Path) -> FileEntry:
    """Movie or episode, and a name, from the file name (and its folders)."""
    stem = path.stem
    m = EPISODE_RE.search(stem)
    if not m:
        return FileEntry(path, "movie", _clean(stem))
    season, ep, ep2 = int(m.group(1)), int(m.group(2)), m.group(3)
    show = _clean(stem[:m.start()])
    if not show:
        folder = path.parent
        if re.fullmatch(r"(?i)season\s*\d+|s\d+|specials", folder.name):
            folder = folder.parent
        show = _clean(folder.name)
    title = _clean(stem[m.end():])
    code = f"S{season:02d}E{ep:02d}" + (f"-E{int(ep2):02d}" if ep2 else "")
    return FileEntry(path, "episode", f"{show} - {code}" + (f" - {title}" if title else ""))


def destination(cfg, entry: FileEntry, ext: str) -> Path:
    """Where the encode goes. Raises ValueError for an episode name without "Show - S01E02"."""
    if entry.kind == "episode":
        m = NAMED_EPISODE_RE.match(entry.name.strip())
        if not m:
            raise ValueError(f'"{entry.name}": an episode needs a name like "Show - S01E02 - Title"')
        season_dir = Path(cfg.paths.series_dir) / safe_name(m.group("show")) / f"Season {int(m.group('s')):02d}"
        return season_dir / f"{safe_name(entry.name.strip())}.{ext}"
    display = movie_name(cfg.behavior.naming, override=entry.name.strip())[0]
    return movie_path(cfg.paths.output_dir, display, ext)


def make_job(cfg, entry: FileEntry, delete_source: bool = False, duration: float | None = None) -> Job:
    from discrip import handbrake
    disc = "dvd" if entry.disc == "dvd" else None
    pf, pn = cfg.handbrake.series_preset(disc) if entry.kind == "episode" else cfg.handbrake.movie_preset(disc)
    ext = handbrake.output_ext_for(cfg.handbrake.output_ext, pf, pn)
    dst = destination(cfg, entry, ext)
    label = dst.stem if entry.kind == "episode" else movie_name(cfg.behavior.naming, override=entry.name.strip())[0]
    return Job(src=str(entry.path), dst=str(dst), preset_file=str(pf), preset_name=pn,
               expected_duration=int(duration) if duration else None, delete_raw=delete_source,
               label=label, kind=entry.kind)
