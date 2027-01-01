"""A film that belongs in a show: The Clone Wars' film is the third thing to watch, between two episodes.

The film stays among the films. Here DiscRip only remembers its place. On your server, after you moved both, the show's
folder gets the same file under a second name (showlinks.py), as a special of the show (season 0), with a small .nfo file
that says where among the episodes it goes. Jellyfin shows it there, and "next up" goes through it (tried in Jellyfin
12.4). No episode gets another number. The numbers start at 101, so they never meet a special the show has on TMDB."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from discrip import jobqueue, series
from discrip.logsetup import log
from discrip.naming import movie_name, strip_id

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


def remember(state_dir, job) -> None:
    """Keep where this film goes, for when it is on your server; the film may be gone from the queue by then."""
    from discrip import showlinks
    from discrip.library import _name_year
    place = Place(**job.place)
    show, show_year = _name_year(place.show)
    showlinks.remember(state_dir, *_name_year(job.label), place.show, place, show_year)


def forget(state_dir, label: str, place: dict) -> None:
    from discrip import showlinks
    from discrip.library import _name_year
    showlinks.forget(state_dir, *_name_year(label), place["show"])


def remember_quietly(state_dir, job, old_label: str = "") -> None:
    """An encoded or renamed film; nobody is there to tell."""
    try:
        if old_label and old_label != job.label:
            forget(state_dir, old_label, job.place)
        remember(state_dir, job)
    except OSError as exc:
        log.warning("The place of %s in %s wasn't kept: %s", job.label, job.place.get("show"), exc)


def put_in_show(cfg, queue, job, place: Place) -> str:
    """A film in the queue is part of a show from now on."""
    if not can_place(job):
        raise ValueError("This film can't be put in a show right now")
    take_out(cfg, queue, job)
    queue.update(job, place=asdict(place))
    remember(cfg.state_dir, job)
    return f"{job.label}: it is watched {place.text()}, once it is linked on your server"


def take_out(cfg, queue, job) -> str:
    """Only a film again. A second name an earlier DiscRip (0.8.8.3) made here goes, but never when the film itself isn't there."""
    if job.status == jobqueue.DONE and _ours(job.in_show) and not Path(job.dst).is_file():
        raise ValueError(f"The movie isn't where DiscRip put it ({job.dst}), so the one in the show is left alone")
    _clear(job.in_show)
    if job.place:
        forget(cfg.state_dir, job.label, job.place)
    queue.update(job, place={}, in_show="")
    return f"{job.label}: it isn't part of the show any more"
