"""A film that belongs in a show: The Clone Wars' film is the third thing to watch, between two episodes.

Jellyfin is told it is a special of the show (season 0) with a place among the episodes, in a small .nfo file beside
it. It then shows the film in that place in the season, and "next up" goes through it (tried in Jellyfin 12.4). No
episode gets another number. The numbers start at 101, so they never meet a special the show has on TMDB.

A film that comes last in a season is simply its next episode (S5.E14): then it needs no note."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from discrip import jobqueue, series
from discrip.logsetup import log
from discrip.naming import long_path, movie_name, safe_name, strip_id

KIND = "showfilm"                 # Job.kind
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


def free_number(cfg, queue, place: Place, ids=()) -> tuple[int, int]:
    """(season, episode) for the film: the one after the season's last episode, or the next free special from 101. Also
    after the episodes the season has but that aren't ripped yet, as far as DiscRip knows its length."""
    season = place.season if place.where == SEASON else 0
    folder = series.season_dir(cfg, place.show, season, *ids)
    taken = set(series.library_episodes(cfg, place.show, season, *ids))
    for j in queue.jobs if queue else []:
        code = series.file_episodes(Path(j.dst).name)
        if code and code[0] == season and Path(j.dst).parent == folder:
            taken.update(code[1])
    taken.update(n for s, n in on_server(cfg, place.show) or [] if s == season)
    if season:
        taken.update(series.season_length(s) for s in series.SessionStore(cfg.state_dir).all()
                     if s.season == season and series.same_show(s.show, place.show))
        return season, max(taken, default=0) + 1
    number = FIRST_NUMBER
    while number in taken:
        number += 1
    return 0, number


def destination(cfg, queue, film: str, place: Place, ext: str, ids=()) -> Path:
    """The film's file in the show's folder (or its season's), with its number."""
    season, number = free_number(cfg, queue, place, ids)
    title = movie_name(cfg.behavior.naming, override=film)[1]
    name = series.episode_name(cfg.series.naming, place.show, season, number, title)
    return series.season_dir(cfg, place.show, season, *ids) / f"{safe_name(name)}.{ext.lstrip('.')}"


def _nfo(path: Path) -> Path:
    return path.with_suffix(".nfo")


def nfo_text(film: str, place: Place, number: int) -> str:
    _, title, year = movie_name("{title}", override=film)
    return (f'<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n{MARK}\n<episodedetails>\n'
            "  <lockdata>true</lockdata>\n"                       # or Jellyfin looks for the show's own special no. 101
            f"  <title>{escape(title)}</title>\n" + (f"  <year>{year}</year>\n" if year else "")
            + f"  <season>0</season>\n  <episode>{number}</episode>\n  {place.airs()}\n</episodedetails>\n")


def write_note(job, path: Path) -> None:
    """The .nfo for the film at `path`. Never raises: without it the film is only a special."""
    code = series.file_episodes(path.name)
    if not job.place or not code or code[0]:              # an ordinary episode number says it all
        return
    try:
        long_path(path.parent).mkdir(parents=True, exist_ok=True)
        long_path(_nfo(path)).write_text(nfo_text(job.label, Place(**job.place), code[1][0]), encoding="utf-8")
    except OSError as exc:
        log.warning("Couldn't write %s: Jellyfin won't know where in the show the film goes (%s)", _nfo(path), exc)


def drop_note(path: Path) -> None:
    """Take DiscRip's own .nfo away again; one that isn't DiscRip's stays."""
    try:
        if MARK in _nfo(path).read_text(encoding="utf-8", errors="replace"):
            _nfo(path).unlink()
    except OSError:
        pass


def film_name(path: Path) -> str:
    """'The Clone Wars (2008)' from the .nfo beside a film in a show; "" without one."""
    try:
        root = ElementTree.parse(_nfo(path)).getroot()
    except (OSError, ElementTree.ParseError):
        return ""
    title, year = root.findtext("title") or "", root.findtext("year")
    return f"{title} ({year})" if title and year else title


def can_place(job) -> bool:
    """A film in the queue (not one on two discs) that can be put in a show, or moved to another place in it."""
    return job.kind in ("movie", KIND) and job.status != jobqueue.RUNNING and not (job.part or job.stage or job.review)


def put_in_show(cfg, queue, job, place: Place, ids=()) -> str:
    """Make a film in the queue (also an encoded one) part of a show. Undo rename takes it back."""
    if not can_place(job):
        raise ValueError("This film can't be put in a show right now")
    old, was, label = Path(job.dst), job.kind, job.label
    code = series.file_episodes(old.name)
    if was == KIND and code and code[0] == (place.season if place.where == SEASON else 0) \
            and series.show_dir(cfg, place.show, *ids) in old.parents:
        new = old                                                # its number still fits the place
    else:
        new = destination(cfg, queue, strip_id(label), place, old.suffix, ids)
        said = jobqueue.move_output(queue, job, new, cleanup_levels=1)
        if Path(job.dst) != new:
            raise ValueError(said)
    if new != old:
        drop_note(old)
    first = job.renamed if was == KIND and len(job.renamed) == 4 else [str(old), label, "", was]
    queue.update(job, kind=KIND, place=asdict(place), sure="", name_later={}, reminder="",
                 renamed=[first[0], first[1], str(new), first[3]] if first[3] == "movie" else [])
    if job.status == jobqueue.DONE and new.is_file():
        write_note(job, new)
    return f"{label}: it is watched {place.text()} now ({new})"


def after_move(queue, job, old: Path) -> None:
    """A film in a show was renamed, or is a film of its own again."""
    if not job.place or Path(job.dst) == old:
        return
    drop_note(old)
    if job.kind != KIND:
        queue.update(job, place={})
    elif job.status == jobqueue.DONE:
        write_note(job, Path(job.dst))
