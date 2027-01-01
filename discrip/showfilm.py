"""A film that belongs in a show: The Clone Wars' film is the third thing to watch, between two episodes.

The film stays among the films. The show's folder gets the same file under a second name (a hard link, which takes no
space; a copy where the drive can't do that), as a special of the show (season 0), with a small .nfo file that says where
among the episodes it goes. Jellyfin shows it there, and "next up" goes through it (tried in Jellyfin 12.4). No episode
gets another number. The numbers start at 101, so they never meet a special the show has on TMDB."""

from __future__ import annotations

import os
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from discrip import jobqueue, series
from discrip.logsetup import log
from discrip.naming import long_path, movie_name, safe_name, strip_id
from discrip.step import Step, copy

KIND = "showfilm"                 # the type in Add files; in the queue it is a film with a `place`
FIRST_NUMBER = 101
MARK = "<!-- DiscRip: a film in this show -->"
START, AFTER, SEASON = "start", "after", "season"


@dataclass
class Place:
    """Where in the show: at its start, after an episode, or after the last episode of a season."""
    show: str
    where: str = AFTER
    season: int = 1
    episode: int = 1

    def text(self) -> str:
        if self.where == START:
            return f"at the start of {self.show}"
        if self.where == SEASON:
            return f"at the end of {self.show} season {self.season}"
        return f"after {self.show} S{self.season}.E{self.episode}"

    def airs(self) -> str:
        """Jellyfin's own words for it. "Before episode 5" also works when the season ends at 4."""
        if self.where == SEASON:
            return f"<airsafter_season>{self.season}</airsafter_season>"
        episode = 1 if self.where == START else self.episode + 1
        return (f"<airsbefore_season>{self.season}</airsbefore_season>\n"
                f"  <airsbefore_episode>{episode}</airsbefore_episode>")


def on_server(cfg, show: str) -> list[tuple[int, int]] | None:
    """The episodes of a show on your server, by the list DiscRip saved last; None when it isn't there. Only the same
    name: a "chronological order" of a show is another show."""
    from discrip import serverfilms
    mine = [s for s in serverfilms.load(cfg.state_dir).get("shows") or [] if s["name"].casefold() == show.strip().casefold()]
    return sorted((int(s), int(n)) for m in mine for s, numbers in m["seasons"].items() for n in numbers) if mine else None


def folder_ids(cfg, show: str) -> tuple:
    """(year, TMDB id, IMDb id) for the folder of a show that has none here. One on your server keeps its name as it is."""
    from discrip.addfiles import _show_ids
    return () if on_server(cfg, show) is not None else _show_ids(cfg, show, 1)


def episodes(cfg, queue, show: str) -> dict[tuple[int, int], str]:
    """{(season, episode): name} of a show, from its folder, the queue and your server, in order. Without season 0. A file with two
    episodes counts as its last one: the film can't be put in the middle of it."""
    folder = series.show_dir(cfg, show)
    try:
        files = [f for f in folder.rglob("*") if f.suffix.lower() in series._LIBRARY_EXTS and ".incomplete." not in f.name
                 and ".pending-review" not in f.parts]
    except OSError:
        files = []
    files += [Path(j.dst) for j in (queue.jobs if queue else []) if j.kind == "episode" and Path(j.dst).is_relative_to(folder)]
    found = {}
    for f in files:
        code = series.file_episodes(f.name)
        if code and code[0]:
            found.setdefault((code[0], code[1][-1]), f.stem)
    for season, n in on_server(cfg, show) or []:
        if season:
            found.setdefault((season, n), f"S{season}.E{n}")
    return dict(sorted(found.items()))


def shows(cfg, queue) -> list[str]:
    """The shows there are: the folders in the TV folder, what is in the queue, and your server's."""
    root = Path(cfg.paths.series_dir)
    try:
        names = {series.show_name(d.name) for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")}
    except OSError:
        names = set()
    for j in queue.jobs if queue else []:
        if j.kind == "episode" and Path(j.dst).is_relative_to(root):
            names.add(series.show_name(Path(j.dst).relative_to(root).parts[0]))
    from discrip import serverfilms
    have = {n.casefold() for n in names}
    names |= {s["name"] for s in serverfilms.load(cfg.state_dir).get("shows") or [] if s["name"].casefold() not in have}
    return sorted(names, key=str.casefold)


def second_name(cfg, queue, film: str, place: Place, ids=()) -> Path:
    """The film's name in the show's folder (or its Season 00), with the next free number and without its ending."""
    folder = series.season_dir(cfg, place.show, 0, *ids)
    taken = set(series.library_episodes(cfg, place.show, 0, *ids))
    for j in queue.jobs if queue else []:
        for p in (Path(j.dst), Path(j.in_show)):
            code = series.file_episodes(p.name)
            if code and not code[0] and p.parent == folder:
                taken.update(code[1])
    taken.update(n for s, n in on_server(cfg, place.show) or [] if not s)
    number = FIRST_NUMBER
    while number in taken:
        number += 1
    title = movie_name(cfg.behavior.naming, override=film)[1]
    return folder / safe_name(series.episode_name(cfg.series.naming, place.show, 0, number, title))


def _beside(name: str, end: str) -> Path:
    """`name` with an ending (with_suffix would cut a title with a dot in it)."""
    return Path(name + end)


def nfo_text(film: str, place: Place, number: int) -> str:
    _, title, year = movie_name("{title}", override=strip_id(film))
    return (f'<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n{MARK}\n<episodedetails>\n'
            "  <lockdata>true</lockdata>\n"                       # or Jellyfin looks for the show's own special no. 101
            f"  <title>{escape(title)}</title>\n" + (f"  <year>{year}</year>\n" if year else "")
            + f"  <season>0</season>\n  <episode>{number}</episode>\n  {place.airs()}\n</episodedetails>\n")


def _ours(name: str) -> bool:
    """What is called `name` in the show's folder was put there by DiscRip: its .nfo says so."""
    try:
        return MARK in _beside(name, ".nfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _same(a: Path, b: Path) -> bool:
    try:
        x, y = a.stat(), b.stat()
    except OSError:
        return False
    return x.st_size == y.st_size and abs(x.st_mtime - y.st_mtime) < 3


def _second(job, src: Path, dst: Path) -> None:
    """The same file under a second name: a link, or a copy on a drive without them."""
    if _same(src, dst):
        return
    part = long_path(dst.with_name(dst.name + ".part"))         # Jellyfin never sees half a file
    part.unlink(missing_ok=True)
    try:
        try:
            os.link(long_path(src), part)
        except OSError as exc:
            log.info("%s can't be linked in the show's folder (%s): it is copied, which takes its space once more", src.name, exc)
            step = Step("Copying the movie to the show", src.stat().st_size)
            if job.status == jobqueue.RUNNING:
                job.step = step
            copy(src, part, step)
            shutil.copystat(src, part)
        os.replace(part, long_path(dst))
    finally:
        part.unlink(missing_ok=True)


def sync(job) -> None:
    """The film is encoded (or changed, or renamed): what the show's folder has of it is made to fit. Raises OSError."""
    film = Path(job.dst)
    if not (job.place and job.in_show and film.is_file()):
        return
    target = _beside(job.in_show, film.suffix)
    if target.exists() and not _ours(job.in_show):
        raise OSError(f"{target.name} is in the show's folder already")
    target.parent.mkdir(parents=True, exist_ok=True)
    number = series.file_episodes(target.name)[1][0]
    _beside(job.in_show, ".nfo").write_text(nfo_text(job.label, Place(**job.place), number), encoding="utf-8")   # first
    _second(job, film, target)
    for p in film.parent.iterdir():                            # its subtitle files too
        if p.suffix.lower() in jobqueue.SUBTITLE_EXTS and p.name.startswith(film.stem + "."):
            _second(job, p, _beside(job.in_show, p.name[len(film.stem):]))


def sync_quietly(job) -> None:
    """sync(), where nobody is there to tell: the film itself is fine without it."""
    try:
        sync(job)
    except OSError as exc:
        log.warning("%s isn't in the show's folder: %s", job.label, exc)


def _clear(name: str) -> None:
    """What DiscRip put in the show's folder for a film goes; the film itself has its own name."""
    if not name or not _ours(name):
        return
    stem = Path(name).name
    for p in list(Path(name).parent.iterdir()):
        if p.name.startswith(stem + ".") and p.suffix.lower() != ".nfo":
            p.unlink()
    _beside(name, ".nfo").unlink()


def can_place(job) -> bool:
    """A film in the queue (not one on two discs) that can be put in a show, or moved to another place in it."""
    return job.kind == "movie" and job.status != jobqueue.RUNNING and not (job.part or job.stage or job.review)


def put_in_show(cfg, queue, job, place: Place, ids=()) -> str:
    """A film in the queue is part of a show from now on; an encoded one is put in the show's folder at once."""
    if not can_place(job):
        raise ValueError("This film can't be put in a show right now")
    folder = series.show_dir(cfg, place.show, *ids)
    if not job.in_show or folder not in Path(job.in_show).parents:
        name = second_name(cfg, queue, strip_id(job.label), place, ids)
        _clear(job.in_show)
        queue.update(job, in_show=str(name))
    queue.update(job, place=asdict(place))
    if job.status == jobqueue.DONE:
        sync(job)
    return f"{job.label}: it is watched {place.text()} ({job.in_show})"


def take_out(queue, job) -> str:
    """Only a film again. What is in the show's folder goes, but never when the film itself isn't there."""
    if job.status == jobqueue.DONE and _ours(job.in_show) and not Path(job.dst).is_file():
        raise ValueError(f"The movie isn't where DiscRip put it ({job.dst}), so the one in the show is left alone")
    _clear(job.in_show)
    queue.update(job, place={}, in_show="")
    return f"{job.label}: it isn't part of the show any more"
