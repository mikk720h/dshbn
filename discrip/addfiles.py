"""Video files you already have (old rips, downloads) put in the encode queue: as a movie
(Movies/Name (Year)/Name (Year).ext) or as an episode (TV/Show/Season 01/Show - S01E02 - Title.ext)."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from discrip import proc, tracks
from discrip.jobqueue import Job
from discrip.logsetup import log
from discrip import showfilm
from discrip.naming import clean_label, id_tag, movie_name, plan_movie_outputs, safe_name

VIDEO_EXTS = {".mkv", ".mp4", ".m4v", ".m2ts", ".mts", ".ts", ".avi", ".mov", ".vob", ".wmv", ".webm", ".mpg",
              ".mpeg"}
EPISODE_RE = re.compile(r"(?i)\bS(\d{1,2})[ ._-]?E(\d{1,3})(?:[ ._-]?-?E(\d{1,3}))?\b")
NAMED_EPISODE_RE = re.compile(r"^(?P<show>.+?)\s*-\s*S(?P<s>\d{1,2})E(?P<e>\d{1,3})(?:-E(?P<e2>\d{1,3}))?\b")


@dataclass
class FileEntry:
    path: Path
    kind: str = "movie"         # movie | episode | showfilm (a film in a show, see `place`)
    name: str = ""              # "Alien (1979)" or "Show - S01E02 - Title"
    disc: str = "bluray"        # bluray | dvd: which HandBrake preset
    place: showfilm.Place | None = None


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
        from discrip.series import show_name
        show = _clean(show_name(folder.name))        # without the year and id of "Lost (2004) [tmdbid-4607]"
    title = _clean(stem[m.end():])
    code = f"S{season:02d}E{ep:02d}" + (f"-E{int(ep2):02d}" if ep2 else "")
    return FileEntry(path, "episode", f"{show} - {code}" + (f" - {title}" if title else ""))


def destination(cfg, entry: FileEntry, ext: str, ids=None) -> Path:
    """Where the encode goes. Raises ValueError for an episode name without "Show - S01E02"."""
    if entry.kind == "episode":
        m = NAMED_EPISODE_RE.match(entry.name.strip())
        if not m:
            raise ValueError(f'"{entry.name}": an episode needs a name like "Show - S01E02 - Title"')
        from discrip.series import episode_name, season_dir
        found = (ids or _show_ids)(cfg, m.group("show"), int(m.group("s")))
        show, season, last = m.group("show"), int(m.group("s")), m.group("e2")
        title = re.sub(r"^\s*[-∙·•]\s*", "", entry.name.strip()[m.end():]).strip()
        name = episode_name(cfg.series.naming, show, season, int(m.group("e")), title, int(last) if last else None)
        return season_dir(cfg, show, season, *found) / f"{safe_name(name)}.{ext}"      # named like a disc's episodes
    display, name, year = movie_name(cfg.behavior.naming, override=entry.name.strip())
    return plan_movie_outputs(cfg.paths.output_dir, display, ext, [None], {}, _film_tag(cfg, name, year))[0][1]


def _show_ids(cfg, show: str, season: int) -> tuple:
    """(year, TMDB id, IMDb id) for a show's new folder: "Lost (2004) [imdbid-tt0411008] [tmdbid-4607]". Not looked up for a show that
    has its folder already: that one is used."""
    from discrip.pipeline import settle_show
    from discrip.series import Session, show_dir
    if cfg.behavior.folder_ids == "none" or show_dir(cfg, show).is_dir():
        return ()
    bare = re.match(r"^(.*?)\s*\((\d{4})\)$", show.strip())        # "Heroes (2006)": the show and its year
    s = Session(bare.group(1) if bare else show, season, year=int(bare.group(2)) if bare else None)
    settle_show(cfg, s)
    return s.year, s.tmdb_id, s.imdb_id


def _film_tag(cfg, name: str, year: int | None) -> str:
    """The film's ids for its folder. Only with a year: a name alone fits too many films."""
    if cfg.behavior.folder_ids == "none" or not name or not year:
        return ""
    from discrip.pipeline import film_imdb_id
    from discrip.series import tmdb_info
    found = tmdb_info(cfg.tmdb.api_key, "movie", name, year)[2] if cfg.tmdb.api_key else None
    return id_tag(cfg.behavior.folder_ids, found, film_imdb_id(cfg, name, year, found))


def track_fields(cfg, mkvmerge, path: Path, ext: str) -> dict:
    """Which of the file's tracks to keep, by the same settings as for a disc (MKV only; {} = all in your languages)."""
    if mkvmerge is None or Path(path).suffix.lower() != ".mkv":
        return {}
    try:
        info = json.loads(proc.capture(mkvmerge.cmd("-J", path), timeout=120).stdout)
        choice = tracks.choose_in_file(info, cfg.languages, text_subtitles=ext in ("mp4", "m4v"))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log.warning("Couldn't read the tracks of %s (%s): all tracks in your languages are kept", Path(path).name, exc)
        return {}
    if choice is None:
        return {}
    log.info("%s: keeping %s, by your settings", Path(path).name, choice.summary())
    return {"audio_tracks": choice.audio, "subtitle_tracks": choice.subtitles}


def make_job(cfg, entry: FileEntry, delete_source: bool = False, duration: float | None = None, ids=None,
             mkvmerge=None, queue=None) -> Job:
    from discrip import handbrake
    disc = "dvd" if entry.disc == "dvd" else None
    pf, pn = cfg.handbrake.series_preset(disc) if entry.kind == "episode" else cfg.handbrake.movie_preset(disc)
    ext = handbrake.output_ext_for(cfg.handbrake.output_ext, pf, pn)
    dst = destination(cfg, entry, ext, ids)
    label = safe_name(entry.name.strip()) if entry.kind == "episode" else movie_name(cfg.behavior.naming, override=entry.name.strip())[0]
    show = {}
    if entry.kind == showfilm.KIND:                 # a film like any other, that is in a show's folder too
        if entry.place is None:
            raise ValueError(f'"{entry.name}": choose where in the show it goes')
        name = showfilm.second_name(cfg, queue, entry.name.strip(), entry.place, showfilm.folder_ids(cfg, entry.place.show))
        show = {"place": asdict(entry.place), "in_show": str(name)}
    return Job(src=str(entry.path), dst=str(dst), preset_file=str(pf), preset_name=pn,
               expected_duration=int(duration) if duration else None, delete_raw=delete_source,
               label=label, kind="movie" if show else entry.kind, **show, **track_fields(cfg, mkvmerge, entry.path, ext))
