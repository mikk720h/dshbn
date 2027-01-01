"""Persistent encode queue (queue.json) and the worker that runs it.

Jobs survive restarts: on start-up any job left 'running' goes back to 'pending', and an
encode interrupted by Ctrl+C / closing the app is re-queued rather than marked failed.
"""

from __future__ import annotations

import json
import logging
import os
import queue as _queue_mod
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from discrip import handbrake, proc, tracknames, verify
from discrip.config import Config
from discrip.logsetup import log
from discrip.naming import long_path, unique_path
from discrip.step import Step, copy
from discrip.tools import Toolset

PENDING, RUNNING, DONE, FAILED, HELD = "pending", "running", "done", "failed", "held"
NEEDS_YOU = (FAILED, HELD)
CANCELLED = "Cancelled by you. The ripped file is kept: Retry failed encodes it after all."     # the error of a job you stopped


@dataclass
class Job:
    src: str                      # raw MKV from MakeMKV
    dst: str                      # final file (or a staging file while naming is held for review)
    preset_file: str
    preset_name: str
    expected_duration: int | None = None
    delete_raw: bool = True
    label: str = ""               # what to show in lists, e.g. "Alien (1979)" or "Matador S01E03"
    kind: str = "movie"           # movie | episode | extra | cut (another version of an episode) | showfilm (a film in a show)
    place: dict = field(default_factory=dict)      # a film in a show: where in it (showfilm.Place)
    flag: str = ""                # e.g. "several cuts ripped, check which is right"
    sure: str = ""                # how sure the film's name is, with the reason (sure.py): "A guess: only ..."
    first: bool = False           # Move to top: before the shorter ones too, with "shortest first" on
    review: str = ""              # series disc key while the final naming waits for review
    audio_tracks: list[int] | None = None      # HandBrake track numbers to keep; None = all
    subtitle_tracks: list[int] | None = None
    extra_languages: list[str] = field(default_factory=list)   # one-time languages kept on top of [languages]
    disc_key: str = ""            # which disc (ContentHash) and title this came from, so an
    title_key: str = ""           # interrupted disc can be resumed with only the missing titles
    layout: str = ""              # the title's track layout (tracks.layout_key), for per-show memory
    original_language: str = ""   # the film's/show's original language: audio named "original"/"dub"
    title_tag: str = ""           # the file's own title (with the original-language title), if any
    part: int = 0                 # a film split over two discs: this is part 1 or 2 of `whole`
    parts: int = 0
    whole: str = ""               # the joined file the parts become (filmlength.join_when_complete)
    move_to: str = ""             # renamed while encoding: the file goes here once it's done
    move_levels: int = 1
    raw_size: int = 0             # the ripped file's size, kept after the raw file is deleted
    xxx: str = ""                 # "wanted": the XXX warning is joined on after the encode; "done"
    work: str = ""                # where the encode is written and checked, in rip_dir, before the library
    renamed: list[str] = field(default_factory=list)   # your last Rename…: [old file, old label, new file]
    disc_kind: str = ""           # "dvd" / "bluray": what this film was ripped from
    raw_left: bool = False        # encoded, but the raw file was being read: deleting it is tried again
    reminder: str = ""            # for you, when it's done: "Remember to delete the DVD version: ..."
    name_later: dict = field(default_factory=dict)    # TMDB was away: {"display", "query"}, looked up again
    by_processor: bool = False    # the graphics card failed on this one: the processor encodes it
    unstuck: bool = False         # it got stuck once and was started again
    away: bool = False            # encoded, but the library drive is gone: moved when it is back
    names_due: bool = False       # the episode check (epcheck.py) isn't done with it yet
    names_ok: bool = False        # you said its episode name is right: the check leaves it alone
    ask_with: list[str] = field(default_factory=list)  # the check wants to ask: are these jobs' names mixed up?
    swapped: list[str] = field(default_factory=list)   # the check gave these jobs each other's names (can be undone)
    swap_told: bool = False       # ... and the window has said so
    danish: str = ""              # Danish subtitles you asked for (opensubs.py): "due", "added", "filled", "machine" (translated), "none"
    danish_why: str = ""          # ... why there are none
    stage: str = ""               # "encoded" (the encode is done, its checks wait), "checking", "moving"
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    status: str = PENDING
    error: str = ""
    attempts: int = 0
    created: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))
    started: str = ""             # when the encode began (for "encoded in 18 min")
    finished: str = ""
    progress: float = 0.0         # not persisted meaningfully; for UIs
    @property
    def cancelled(self) -> bool:
        """You stopped this encode yourself (Cancel encoding). Kept as a failed one, so Retry failed starts it again."""
        return self.status == FAILED and self.error == CANCELLED

    step = None                   # step.Step: what is done with the encoded file right now (not a field: never saved)


class EncodeQueue:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._changed = threading.Condition(self._lock)
        self._ripping = 0
        self.jobs: list[Job] = []
        self._load()

    # -- persistence
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = []
        except (OSError, ValueError) as exc:
            backup = self.path.with_suffix(".broken.json")
            log.error("Queue file %s is unreadable (%s); moved it to %s", self.path, exc, backup)
            try:
                os.replace(self.path, backup)
            except OSError:
                pass
            raw = []
        known = set(Job.__dataclass_fields__)
        self.jobs = [Job(**{k: v for k, v in j.items() if k in known}) for j in raw]

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps([asdict(j) for j in self.jobs], indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)

    # -- operations
    def recover(self) -> int:
        """After a restart: jobs that were running go back to pending."""
        with self._lock:
            n = 0
            for j in self.jobs:
                if j.status == RUNNING:
                    j.status, n = PENDING, n + 1
            if n:
                self.save()
                log.info("Resuming %d interrupted encode(s).", n)
            return n

    def add(self, job: Job) -> Job:
        if not job.raw_size:
            try:
                job.raw_size = Path(job.src).stat().st_size
            except OSError:
                pass
        with self._lock:
            self.jobs.append(job)
            if job.status in NEEDS_YOU:
                self._place(job, "")
            self.save()
            self._changed.notify_all()
        log.info("Queued encode: %s", job.label or Path(job.dst).name)
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return next((j for j in self.jobs if j.id == job_id), None)

    def update(self, job: Job, **changes) -> None:
        with self._lock:
            was = job.status
            for k, v in changes.items():
                setattr(job, k, v)
            if job.status != was:
                self._place(job, was)
            self.save()
            self._changed.notify_all()

    def _place(self, job: Job, was: str) -> None:
        """What needs you is on top: an encode that failed or waits for an answer goes there by itself, and back among
        the others, by when it was added, once it is going again."""
        if job.cancelled:                            # your own doing: it stays where it was
            return
        if (job.status in NEEDS_YOU) == (was in NEEDS_YOU) or not any(j is job for j in self.jobs):
            return
        rest = [j for j in self.jobs if j is not job]
        if job.status in NEEDS_YOU:
            at = next((i for i, j in enumerate(rest) if j.status not in NEEDS_YOU), len(rest))
        elif job.status == PENDING:
            at = next((i for i, j in enumerate(rest) if j.status == PENDING and j.created > job.created), len(rest))
        else:
            return
        self.jobs[:] = [*rest[:at], job, *rest[at:]]

    def in_turn(self, shortest_first: bool = False) -> list[Job]:
        """The waiting encodes in the order they will run: as listed, or the shortest first (what you moved
        to the top still goes before them, and one whose length isn't known comes last)."""
        with self._lock:
            waiting = [j for j in self.jobs if j.status == PENDING]
            every = list(self.jobs)
        if shortest_first:
            waiting.sort(key=lambda j: (not j.first, 0 if j.first else j.expected_duration or float("inf")))
        return _nearly_done_first(waiting, every)

    def next_pending(self, shortest_first: bool = False) -> Job | None:
        return next((j for j in self.in_turn(shortest_first) if not j.away), None)

    def move_to_top(self, job_ids: list[str]) -> None:
        """These waiting encodes run next (after the one that is running), in the order they are listed."""
        with self._lock:
            ids = [j.id for j in self.jobs if j.id in set(job_ids) and j.status == PENDING]
            if not ids:
                return
            for j in self.jobs:                     # an earlier Move to top comes after this one
                j.first = j.id in ids or (j.first and j.status == PENDING)
            at = next(i for i, j in enumerate(self.jobs) if j.status == PENDING)
        if not self.move(ids, at):
            self.save()

    def wait_for_work(self, timeout: float) -> None:
        with self._changed:
            if not any(j.status == PENDING for j in self.jobs) or self._ripping:
                self._changed.wait(timeout)

    # -- a disc is being ripped: new encodes wait, so the disc rips at full speed and comes out sooner
    @contextmanager
    def ripping(self):
        with self._changed:
            self._ripping += 1
        try:
            yield
        finally:
            with self._changed:
                self._ripping -= 1
                self._changed.notify_all()

    @property
    def is_ripping(self) -> bool:
        return self._ripping > 0

    @property
    def disc_first(self) -> bool:
        """A disc rips and isn't paused: encoding waits for it (unless the settings let both run)."""
        return self.is_ripping and not proc.user_paused(proc.RIP)

    def counts(self) -> dict[str, int]:
        with self._lock:
            out: dict[str, int] = {}
            for j in self.jobs:
                out[j.status] = out.get(j.status, 0) + 1
            return out

    def retry_failed(self) -> int:
        with self._lock:
            failed = [j for j in self.jobs if j.status == FAILED]
            for j in failed:
                j.status, j.error, j.unstuck, j.by_processor = PENDING, "", False, False
                self._place(j, FAILED)
            self.save()
            self._changed.notify_all()
            return len(failed)

    def cancel_waiting(self, jobs: list[Job]) -> int:
        """Those of `jobs` that wait for their encode are cancelled; their ripped files stay."""
        with self._lock:
            waiting = [j for j in jobs if j.status == PENDING and not j.stage]
            for job in waiting:
                self.update(job, status=FAILED, error=CANCELLED)
                log.info("Cancelled: %s (not encoded, the ripped file is kept)", job.label or Path(job.dst).name)
            return len(waiting)

    def clear_failed(self) -> int:
        """Forget failed jobs. Their raw files (if any are left) stay on disk."""
        with self._lock:
            before = len(self.jobs)
            self.jobs = [j for j in self.jobs if j.status != FAILED]
            self.save()
            return before - len(self.jobs)

    def remove(self, job: Job) -> bool:
        with self._lock:
            if job.status == RUNNING or job not in self.jobs:
                return False
            self.jobs.remove(job)
            self.save()
            self._changed.notify_all()
            return True

    def move(self, job_ids: list[str], index: int) -> bool:
        """Move these jobs (in their current order) to position `index` of the list (drag and drop)."""
        with self._lock:
            moving = [j for j in self.jobs if j.id in set(job_ids)]
            if not moving:
                return False
            before = sum(1 for j in self.jobs[:max(index, 0)] if j.id in set(job_ids))
            rest = [j for j in self.jobs if j.id not in set(job_ids)]
            at = max(0, min(index - before, len(rest)))
            new = rest[:at] + moving + rest[at:]
            if [j.id for j in new] == [j.id for j in self.jobs]:
                return False
            self.jobs[:] = new
        self.save()
        with self._changed:
            self._changed.notify_all()
        return True

    def clear_done(self) -> int:
        with self._lock:
            before = len(self.jobs)
            self.jobs = [j for j in self.jobs if j.status != DONE]
            self.save()
            return before - len(self.jobs)


def _nearly_done_first(waiting: list[Job], every: list[Job]) -> list[Job]:
    """A season that lacks only one or two of its encodes gets them before another season of the show begins. What
    you moved to the top stays there."""
    if len(waiting) < 2:
        return waiting
    from discrip.gui.seasonrows import season_of
    left: dict[tuple, list[Job]] = {}
    for j in waiting:
        key = season_of(j)
        if key:
            left.setdefault(key, []).append(j)
    if len(left) < 2:
        return waiting
    begun: dict[tuple, int] = {}
    for j in every:
        key = season_of(j) if j.status in (DONE, RUNNING) else None
        if key:
            begun[key] = begun.get(key, 0) + 1
    out = list(waiting)
    for key, jobs in left.items():
        if len(jobs) > 2 or begun.get(key, 0) < 3:
            continue
        at = next((i for i, j in enumerate(out) if not j.first and (k := season_of(j)) and k[0] == key[0] and k != key
                   and begun.get(k, 0) == 0), None)          # the first episode of a season not begun yet
        if at is None:
            continue
        late = [j for j in out[at:] if j in jobs]
        out = out[:at] + late + [j for j in out[at:] if j not in late]
    return out


SUBTITLE_EXTS = {".srt", ".ass", ".ssa", ".vtt", ".sup", ".sub", ".idx"}


def _move_subtitles(old: Path, new: Path) -> None:
    """Subtitle files named after a film or episode ("Alien.da.srt") follow it, or players don't find them."""
    for p in list(old.parent.iterdir()):
        if p.suffix.lower() in SUBTITLE_EXTS and p.name.startswith(old.stem + "."):
            to = new.with_name(new.stem + p.name[len(old.stem):])
            try:
                if not to.exists():
                    os.replace(p, to)
            except OSError as exc:
                log.warning("%s didn't follow to the new name: %s", p.name, exc)


def move_output(queue: EncodeQueue, job: Job, new_dst: Path, label: str | None = None,
                cleanup_levels: int = 1) -> str:
    """Point a job at a new output file; an already encoded file is moved there. Returns a message.
    Afterwards up to `cleanup_levels` now-empty folders above the old file are removed (never more)."""
    new_dst = Path(new_dst)
    if job.status == RUNNING:
        return f"{job.label}: still encoding, rename it when it's done"
    old = Path(job.dst)
    if new_dst == old:
        if label is not None and label != job.label:
            queue.update(job, label=label)
        return f"{job.label}: unchanged"
    if job.status == DONE and old.is_file():
        if new_dst.exists():
            return f"{job.label}: {new_dst} already exists, not moved"
        new_dst.parent.mkdir(parents=True, exist_ok=True)
        os.replace(old, new_dst)
        _move_subtitles(old, new_dst)
        _remove_empty_dirs(old.parent, cleanup_levels)
    queue.update(job, dst=str(new_dst), **({"label": label} if label is not None else {}))
    return f"{label or job.label}: {new_dst}"


def _renamed_to(gone: Path) -> list[Path]:
    """The folders beside `gone` (not there any more) that can be it under a new name: the same ids, or the
    same name without a different year. Raises OSError when the drive can't be read."""
    from discrip.series import _bare_show, folder_imdb_id, folder_tmdb_id, same_ids
    name, year = _bare_show(gone.name)
    tmdb_id, imdb_id = folder_tmdb_id(gone.name), folder_imdb_id(gone.name)
    out = []
    for d in gone.parent.iterdir():
        other, its_year = _bare_show(d.name)
        its = folder_tmdb_id(d.name)
        if same_ids(d.name, tmdb_id, imdb_id) or (other == name and not (year and its_year and year != its_year)
                                                  and not (tmdb_id and its and tmdb_id != its)):
            if d.is_dir():
                out.append(d)
    return out


def follow_show_folder(cfg: Config, queue: EncodeQueue, job: Job) -> None:
    """Before an episode is encoded: its show's folder may have been renamed since it was queued ("Lost (2004)
    [tmdbid-4607]" got its IMDb id too). Then it goes there, instead of making the old folder again."""
    if job.kind not in ("episode", "cut", "showfilm"):
        return
    try:
        root = Path(cfg.paths.series_dir)
        rest = Path(job.dst).relative_to(root)
        folder = root / rest.parts[0]
        if len(rest.parts) < 2 or folder.is_dir():
            return
        found = _renamed_to(folder)
    except (OSError, ValueError):
        return
    if len(found) == 1:
        log.info("%s goes in %s: its folder was renamed", job.label or rest.name, found[0].name)
        queue.update(job, dst=str(found[0].joinpath(*rest.parts[1:])))


def find_moved(queue: EncodeQueue, job: Job) -> bool:
    """A finished file whose folder was renamed outside DiscRip ("My Name Is Earl" is now "My Name Is Earl
    (2005) [tmdbid-2317]"): the queue entry points at it again. True when the file is there (also when it
    never moved). Only the same name, and only when just one folder fits; nothing on the disk is touched."""
    dst = Path(job.dst)
    try:
        if dst.is_file():
            return True
        if job.status != DONE:
            return False
        gone = dst.parent                       # the highest folder that isn't there any more
        while not gone.parent.is_dir():
            if gone.parent == gone:
                return False
            gone = gone.parent
        if gone.is_dir():
            return False                        # the folder is there, the file isn't
        rest = dst.relative_to(gone)
        hits = [d / rest for d in _renamed_to(gone) if (d / rest).is_file()]
    except (OSError, ValueError):
        return False
    if len(hits) != 1:
        return False
    log.info("%s is in %s now", dst.name, hits[0].parent)
    queue.update(job, dst=str(hits[0]))
    return True


def move_output_later(queue: EncodeQueue, job: Job, new_dst: Path, label: str | None = None,
                      cleanup_levels: int = 1) -> str:
    """move_output, or, for a job being encoded right now, the new name at once and the move as soon
    as the encode is done."""
    if job.status != RUNNING:
        return move_output(queue, job, new_dst, label, cleanup_levels)
    queue.update(job, move_to=str(new_dst), move_levels=cleanup_levels, **({"label": label} if label else {}))
    return f"{label or job.label}: moved to {new_dst} when its encode is done"


def rename_job(queue: EncodeQueue, job: Job, new_name: str) -> str:
    """New file name (without extension) for one job. A movie's own folder ("Alien (1979)/") is renamed too."""
    from discrip.naming import safe_name, strip_id
    new_name = safe_name(new_name.strip())
    if not new_name:
        raise ValueError("The name can't be empty")
    old = Path(job.dst)
    folder = old.parent
    own_folder = job.kind == "movie" and strip_id(folder.name) == old.stem
    if own_folder:            # a new name is another film: its TMDB id ("[tmdbid-348]") goes too
        folder = folder.parent / new_name
    label, new = job.label, folder / f"{new_name}{old.suffix}"
    if job.place:                                 # "S0.E101 ∙ The Clone Wars": the film is called what follows the number
        from discrip.retitle import parse
        code, had = parse(new_name), parse(old.stem)
        if code is None or had and code[0] != had[0]:
            raise ValueError(f'Keep the number in front, as in "{old.stem}": Jellyfin goes by it')
        m = re.search(r" \(\d{4}\)$", label)
        year = m[0] if m and not re.search(r"\(\d{4}\)$", code[3]) else ""
        said = move_output(queue, job, new, label=(code[3] + year if code[3] else label), cleanup_levels=0)
        from discrip import showfilm
        showfilm.after_move(queue, job, old)
        queue.update(job, renamed=[])
        return said
    said = move_output(queue, job, new, label=new_name, cleanup_levels=1 if own_folder else 0)
    if Path(job.dst) == new != old:
        queue.update(job, renamed=[str(old), label, str(new)], sure="")     # named by you now
    return said


def can_undo_rename(job: Job) -> bool:
    """Your last rename can be taken back: nothing else has moved the file since."""
    return len(job.renamed) in (3, 4) and job.dst == job.renamed[2] and job.status != RUNNING


def undo_rename(queue: EncodeQueue, job: Job) -> str:
    """Back to the name (and a film's own folder) from before the last rename."""
    if not can_undo_rename(job):
        raise ValueError("There is no rename to undo")
    old, label, new = job.renamed[:3]
    was, now = Path(old).parent, Path(new).parent
    # the folders made for it go again, when they are empty
    levels = 0 if was == now else len(now.relative_to(was).parts) if now.is_relative_to(was) else 1
    said = move_output(queue, job, Path(old), label=label, cleanup_levels=levels)
    if job.dst != old:
        raise ValueError(said)                 # another file has the old name now
    queue.update(job, renamed=[], **({"kind": job.renamed[3]} if len(job.renamed) == 4 else {}))
    if job.place:
        from discrip import showfilm
        showfilm.after_move(queue, job, Path(new))
    return said


def can_mark(job: Job) -> bool:
    """An episode in the queue that can be made an extra or another cut of an episode."""
    return job.kind == "episode" and job.status != RUNNING and not job.review


def mark_job(queue: EncodeQueue, job: Job, kind: str, name: str, whole_show: bool = False) -> str:
    """An episode that turns out to be an extra (kind "extra": its file goes in its season's Extras as `name`, or
    in the show's with whole_show), or another version of
    an episode ("cut": it is called `name`, which has the episode's number). Undo rename takes it back."""
    from discrip.naming import safe_name
    name = safe_name(name.strip())
    if not name:
        raise ValueError("The name can't be empty")
    old, label, was = Path(job.dst), job.label, job.kind
    folder = old.parent
    if kind == "extra":                         # as series.episode_path: in its season's folder, so only that shows it
        from discrip.series import file_episodes
        code, in_season = file_episodes(old.name), re.match(r"(?i)season\s*\d+$", folder.name)
        if whole_show:
            folder = folder.parent if in_season else folder
        elif code and not in_season:
            folder = folder / f"Season {code[0]:02d}"
        folder = folder / "Extras"
    new = folder / f"{name}{old.suffix}"
    if new != old and (new.exists() or any(j is not job and Path(j.dst) == new for j in queue.jobs)):
        raise ValueError(f"There is a file called {new.name} there already")
    m = re.match(r"(.*?) S\d+E", label)                    # "Firefly S01E04 Shindig" -> "Firefly"
    said = move_output(queue, job, new, label=f"{m[1]} {name}" if m else name, cleanup_levels=0)
    if Path(job.dst) != new:
        raise ValueError(said)
    queue.update(job, kind=kind, renamed=[str(old), label, str(new), was], sure="", names_due=False, ask_with=[])
    return said


def cut_name(queue: EncodeQueue, job: Job, episode: int, version: str, naming: str) -> str:
    """The file name of another version of `episode` of this job's season: that episode's own name with the version
    after it, from the folder or the queue; else a new name in the [series] naming style, without a title."""
    from discrip.series import episode_name, file_episodes
    dst = Path(job.dst)
    season, numbers = file_episodes(dst.name) or (None, [])
    found = [Path(j.dst) for j in queue.jobs if j is not job and j.kind == "episode" and Path(j.dst).parent == dst.parent]
    try:
        found += [p for p in sorted(dst.parent.iterdir()) if p != dst and p.suffix.lower() in (".mkv", ".mp4", ".m4v")]
    except OSError:
        pass
    for p in found:
        if file_episodes(p.name) == (season, [episode]):
            return f"{p.stem} - {version}"
    if numbers == [episode]:
        return f"{dst.stem} - {version}"
    return episode_name(naming, re.split(r" S\d+E", job.label)[0], season, episode, version)


def _remove_empty_dirs(path: Path, levels: int) -> None:
    for _ in range(levels):
        try:
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()
                path = path.parent
                continue
        except OSError:
            pass
        return


# --------------------------------------------------------------------------- running jobs

EncodeProgressFn = Callable[[Job, float, str, float | None], None]


WORK_FOLDER = ".encoding"      # in rip_dir: encodes are written and checked here, then moved to the library


def work_path(cfg: Config, job: Job) -> Path:
    """Where the encode is written and checked before it goes into the library: a folder of its own in
    rip_dir (the PC's own drive), so Jellyfin never sees a file that is half made or not checked yet,
    and a short break in the connection to the library can't spoil an encode that takes an hour."""
    ext = Path(job.dst).suffix or f".{cfg.handbrake.output_ext}"
    return long_path(Path(cfg.paths.rip_dir) / WORK_FOLDER / f"{job.id}{ext}")


def encoding_file(job: Job) -> Path:
    """The file being written right now (HandBrake's '<name>.incomplete.<ext>'), or, once the encode is
    done and the file is checked, the encoded file itself."""
    work = Path(getattr(job, "work", "") or job.dst)
    tmp = work.with_name(f"{work.stem}.incomplete{work.suffix}")
    return work if getattr(job, "stage", "") and work.exists() else tmp


def clean_work_folder(queue: EncodeQueue, cfg: Config) -> int:
    """Encodes left in rip_dir/.encoding by jobs that are gone (cleared from the queue): deleted."""
    folder = Path(cfg.paths.rip_dir) / WORK_FOLDER
    if not folder.is_dir():
        return 0
    wanted = {j.id for j in list(queue.jobs) if j.status != DONE}
    n = 0
    for p in folder.iterdir():
        if p.name.split(".")[0] in wanted:
            continue
        try:
            p.unlink()
            n += 1
        except OSError as exc:
            log.debug("could not delete %s: %s", p, exc)
    if n:
        log.info("Deleted %d left-over encode(s) in %s", n, folder)
    return n


def encode_job(job: Job, cfg: Config, tools: Toolset, on_progress: EncodeProgressFn | None = None) -> Path:
    """The encode itself, into work_path (not the library yet). Returns the encoded file. Raises on failure."""
    src = Path(job.src)
    if not src.is_file():
        raise handbrake.HandBrakeError(f"raw file is gone: {src}")
    tools.require("handbrake")
    langs = cfg.languages.with_extra(job.extra_languages)
    ext = Path(job.dst).suffix.lstrip(".").lower() or cfg.handbrake.output_ext      # the file type this job writes
    extra = handbrake.prepare(Path(job.preset_file), job.preset_name, langs, ext,
                              cfg.handbrake.force_language_override)
    job.step = Step("Comparing its subtitles")             # the window shows what the encode waits for
    from discrip import hearing
    told = hearing.look(tools.mkvmerge, src, job.subtitle_tracks, langs.subtitles, job.disc_key)
    if told:
        job.subtitle_tracks = told[0]
    if job.audio_tracks is not None or job.subtitle_tracks is not None:
        preset = handbrake.load_preset(Path(job.preset_file), job.preset_name)
        extra = handbrake.track_args(extra, job.audio_tracks, job.subtitle_tracks, preset)
    if job.by_processor:
        extra = [*extra, *handbrake.processor_args(handbrake.load_preset(Path(job.preset_file), job.preset_name))]
    job.step = Step("Looking at its picture")
    if _black_and_white(job, cfg, src):
        extra = [*extra, "--grayscale"]
    if cfg.handbrake.fix_interlaced_dvds:                # smoother motion on interlaced/telecined DVDs only
        from discrip import interlace
        try:
            preset = handbrake.load_preset(Path(job.preset_file), job.preset_name)
        except handbrake.HandBrakeError:
            preset = {}
        extra = [*extra, *interlace.args_for(src, preset, tools.mkvmerge)]
    work = work_path(cfg, job)
    job.work = str(work)
    clock = {"at": None, "f": 0.0, "f0": None, "busy": 0.0}

    def cb(f, s, eta):
        now = time.monotonic()                       # time counted only while the encode moves on: not
        if clock["f0"] is None:                      # while it is frozen for a rip or paused
            clock["f0"] = f
        elif f > clock["f"] and now - clock["at"] < 30:
            clock["busy"] += now - clock["at"]
        clock["at"], clock["f"] = now, f
        if on_progress:
            on_progress(job, f, s, eta)
    job.step = None
    out = handbrake.encode(tools.handbrake, Path(job.preset_file), job.preset_name, src, work, extra, cb)
    covered = clock["f"] - (clock["f0"] or 0.0)
    if covered > 0.5 and job.expected_duration and clock["busy"] > 0:
        record_speed(cfg.state_dir, job.preset_name, clock["busy"] / (covered * job.expected_duration))
    if out.stat().st_size == 0:
        out.unlink(missing_ok=True)
        raise handbrake.HandBrakeError(f"{Path(job.dst).name}: the encode is empty")
    return out


def _check_me(cfg: Config, job: Job, work: Path) -> Path:
    """A finished encode that failed its checks: kept in rip_dir as '<name>.CHECK-ME.<ext>' to look at,
    never in the library."""
    dst = Path(job.dst)
    bad = unique_path(long_path(Path(cfg.paths.rip_dir) / f"{dst.stem}.CHECK-ME{dst.suffix}"))
    try:
        os.replace(work, bad)
    except OSError as exc:
        log.warning("Could not keep %s as %s: %s", work, bad.name, exc)
        return work
    return bad


class LibraryAway(OSError):
    """The library's drive is gone: the finished encode waits for it."""


MOVE_TRIES = 4                 # the library can be away for a moment (a NAS waking up, Wi-Fi)
MOVE_WAIT = 30.0               # seconds before the 2nd try; doubled each time


def into_library(work: Path, dst: Path, stopping: Callable[[], bool] = lambda: False,
                 wait: float = MOVE_WAIT, *, job: Job | None = None) -> Path:
    """Move the checked encode to its place in the library. On the same drive it is a rename; to another
    drive it is copied as '<name>.part' first (a file Jellyfin ignores) and renamed when complete, so
    the library only ever has whole files. Tried again a few times if the library can't be reached.
    Returns the file's place (' - 2' added if the name was taken). `job.step` tells how far the copy is."""
    def told(size: int = 0) -> Step:
        step = Step("Copying to library" if size else "Moving it into your library", size)
        if job is not None:
            job.step = step
        return step
    for attempt in range(1, MOVE_TRIES + 1):
        target = unique_path(long_path(dst))
        part = target.with_name(target.name + ".part")
        step = told()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.replace(work, target)
                return target
            except OSError:
                pass                                   # another drive: copy it over
            try:
                step = told(work.stat().st_size)
                copy(work, part, step)
                os.replace(part, target)
            except BaseException:
                part.unlink(missing_ok=True)
                raise
            try:
                work.unlink()
            except OSError as exc:
                log.warning("Could not delete %s after copying it to the library: %s", work, exc)
            return target
        except OSError as exc:
            if attempt == MOVE_TRIES and not stopping():
                from discrip import libcheck
                if not libcheck.answers(dst.parent):
                    raise LibraryAway(f"the library drive is gone ({exc})") from exc
            if attempt == MOVE_TRIES or stopping():
                raise OSError(f"could not put {dst.name} in the library ({exc}); the finished encode is kept "
                              f"in {work} and Retry puts it there without encoding it again") from exc
            pause = wait * 2 ** (attempt - 1)
            log.warning("Could not reach %s (%s); trying again in %.0f s", dst.parent, exc, pause)
            step.text, step.retry_at = "The library doesn't answer", time.time() + pause
            end = time.monotonic() + pause
            while time.monotonic() < end and not stopping():
                time.sleep(min(1.0, pause))
    raise AssertionError("unreachable")


def finish_job(job: Job, cfg: Config, tools: Toolset, shared: Callable[[Job], bool] | None = None,
               queue: EncodeQueue | None = None, stopping: Callable[[], bool] = lambda: False) -> Path:
    """Check the encoded file (job.work), name its tracks, then move it into the library (job.move_to or
    job.dst) and delete the raw file (not when `shared(job)` says another waiting encode uses it).
    Returns the file in the library. Raises on failure: a file that fails a check is kept as CHECK-ME."""
    def stage(name: str) -> None:
        if queue is not None:
            queue.update(job, stage=name)
        else:
            job.stage = name

    def doing(text: str) -> None:
        job.step = Step(text)
    src, work = Path(job.src), Path(job.work)
    if not work.is_file():
        raise handbrake.HandBrakeError(f"the encoded file is gone: {work}")
    langs = cfg.languages.with_extra(job.extra_languages)
    doing("Checking its length and tracks")
    stage("checking")
    tolerance = max(5.0, (job.expected_duration or 0) * 0.005)
    try:
        verify.verify_file(work, langs, tools.mkvmerge, tools.ffprobe, "encoded file",
                           job.expected_duration, tolerance)
    except verify.VerifyError as exc:
        bad = _check_me(cfg, job, work)
        stage("")
        raise verify.VerifyError(f"{exc} (kept as {bad})") from exc
    if cfg.behavior.check_playback:                    # plays at the start, middle and end?
        from discrip import playcheck
        doing("Checking that it plays")
        probed = verify.probe(work, tools.mkvmerge, tools.ffprobe)    # the file's own length, not the disc's
        bad_at = playcheck.check_plays(work, (probed.duration if probed else None) or job.expected_duration)
        if bad_at:
            broken = _check_me(cfg, job, work)
            stage("")
            raise verify.VerifyError(f"{Path(job.dst).name} shows no picture at {', '.join(bad_at)} (kept as "
                                     f"{broken}; the raw rip is kept: Retry encodes it again)")
    danish = cfg.behavior.danish_track_names
    doing("Naming its tracks")
    tracknames.name_audio_tracks(tools.mkvmerge, work, job.original_language, danish)   # "English AAC 5.1 (dub)"
    if job.title_tag:
        tracknames.set_file_title(tools.mkvmerge, work, job.title_tag)
    if cfg.languages.drop_warning_line and job.kind in ("movie", "episode", "cut", "showfilm"):    # "This film contains violence"
        from discrip import warnline
        warnline.drop_warnings(tools.mkvmerge, work)
    doing("Checking its subtitles")
    counts = _subtitle_lines(tools, work, job)
    if job.subtitle_tracks:                                # a subtitle picked on purpose: make sure it has lines
        _check_subtitles_not_empty(job, counts, work, Path(job.dst).name)
    tracknames.name_subtitles(tools.mkvmerge, work, counts, danish)
    stage("moving")
    dst = Path(job.move_to or job.dst)
    from discrip import showfilm
    if job.place and not dst.exists():                     # before the film, so Jellyfin never sees it without its place
        showfilm.write_note(job, dst)
    target = into_library(work, dst, stopping, job=job)
    if job.place and target != dst:
        showfilm.write_note(job, target)
    if target != dst:
        log.warning("%s already exists; wrote %s instead", dst.name, target.name)
    if queue is not None:
        queue.update(job, dst=str(target), move_to="", stage="", work="")
    else:
        job.dst, job.move_to, job.stage, job.work = str(target), "", "", ""
    from discrip import libcheck
    libcheck.remember_disc(cfg.state_dir, target, libcheck.disc_label(cfg.state_dir, job.disc_key),
                           time.strftime("%Y-%m-%d %H:%M"))
    if job.delete_raw:
        if shared is not None and shared(job):
            log.warning("Kept raw file %s: another waiting encode uses it too", src.name)
        else:
            gone = _delete_raw(src)
            if queue is not None:
                queue.update(job, raw_left=not gone)           # tried again later (EncodeWorker._delete_left)
    return target


def run_job(job: Job, cfg: Config, tools: Toolset, on_progress: EncodeProgressFn | None = None,
            shared: Callable[[Job], bool] | None = None) -> Path:
    """Encode + verify + move into place + delete the raw file, in one go (encode_job, then finish_job).
    Raises on failure."""
    encode_job(job, cfg, tools, on_progress)
    job.stage = "encoded"
    return finish_job(job, cfg, tools, shared)


SPEED_FILE = "encode_speed.json"
SPEED_KEEP = 8


def record_speed(state_dir: Path, preset: str, rate: float) -> None:
    """Remember how fast an encode with `preset` ran: seconds of encoding per second of video (the last
    few encodes per preset), so the time left is right before the next encode has even started."""
    import json
    path = Path(state_dir) / SPEED_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data[preset] = (list(data.get(preset) or []) + [round(rate, 4)])[-SPEED_KEEP:]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    except OSError as exc:
        log.debug("encode speed not saved: %s", exc)


def learned_rate(state_dir: Path, preset: str) -> float | None:
    """The usual speed of `preset` on this PC (the middle of the last few encodes); None before the first."""
    import json
    try:
        rates = sorted(json.loads((Path(state_dir) / SPEED_FILE).read_text(encoding="utf-8")).get(preset) or [])
    except (OSError, ValueError, AttributeError):
        return None
    return rates[len(rates) // 2] if rates else None


_bw_by_disc: dict[str, bool | None] = {}     # one check per disc: every episode of a show looks alike


def _black_and_white(job: Job, cfg: Config, src: Path) -> bool:
    """[handbrake] grayscale_for_bw: is this film black and white (a few frames, looked at with VLC)?
    Checked once per disc; extras are never checked (a colour film's extras can be black and white)."""
    if not cfg.handbrake.grayscale_for_bw or job.kind not in ("movie", "episode", "cut"):
        return False
    key = f"{job.disc_key}:{job.kind}" if job.disc_key and job.kind == "episode" else str(src)
    if key not in _bw_by_disc:
        from discrip import bwcheck
        _bw_by_disc[key] = bwcheck.is_black_and_white(src, job.expected_duration)
    return bool(_bw_by_disc[key])


def _subtitle_lines(tools: Toolset, out: Path, job: Job) -> dict[int, int]:
    """{subtitle number: lines} of the finished file, when they are needed: a subtitle picked on purpose, or
    more than one (is one of them only the signs?)."""
    from discrip import subcheck
    probed = verify.probe(out, tools.mkvmerge, tools.ffprobe)
    n = sum(1 for t in probed.tracks if t.type == "subtitle") if probed else 0
    if out.suffix.lower() != ".mkv" or not (job.subtitle_tracks or n > 1):
        return {}
    counts = dict(subcheck.line_counts(tools.mkvmerge, out) or {})
    if n > 1 and len(counts) < n:                         # a DVD's subtitles are counted another way
        counts.update(subcheck.vobsub_counts(tools.mkvmerge, out) or {})
    return counts


def _check_subtitles_not_empty(job: Job, counts: dict[int, int], out: Path, name: str = "") -> None:
    empty = [n for n, c in (counts or {}).items() if c == 0]
    if empty:
        note = f"subtitle {', '.join(map(str, empty))} is empty in the finished file"
        log.warning("%s: %s (check it with File > Check subtitles)", name or out.name, note)
        job.flag = f"{job.flag}; {note}" if job.flag else note


def _delete_raw(src: Path, again: bool = False) -> bool:
    """False when it is still there (on Windows a file that is being read can't be deleted)."""
    try:
        src.unlink()
        log.info("Deleted raw file %s", src.name)
        parent = src.parent
        if parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
    except OSError as exc:
        if src.exists():
            log.log(logging.DEBUG if again else logging.WARNING,
                    "Could not delete raw file %s: %s (DiscRip tries again later)", src, exc)
            return False
        log.debug("%s: %s", src.parent, exc)
    return True


def remove_raw_folder(queue: "EncodeQueue", cfg: Config, job: Job) -> bool:
    """The disc's raw folder (in rip_dir), once nothing in the queue still needs a file in it:
    deleted with whatever is left in it (titles that were not used, half files, logs).
    Never while a disc rips (it may be ripping into it), never outside rip_dir."""
    if not job.delete_raw or not job.disc_key or queue.is_ripping:   # disc_key: ripped here, not added
        return False
    folder = Path(job.src).parent
    try:
        rip_dir = Path(cfg.paths.rip_dir).resolve()
        if not folder.is_dir() or folder.resolve().parent != rip_dir:
            return False
    except OSError:
        return False
    for j in list(queue.jobs):
        if j.status != DONE and Path(j.src).parent == folder:
            return False                    # waiting, held or failed: its raw file stays
    try:
        shutil.rmtree(folder)
    except OSError as exc:
        log.warning("Could not delete raw folder %s: %s", folder, exc)
        return False
    log.info("Deleted raw folder %s", folder)
    return True


class EncodeWorker(threading.Thread):
    """Runs queued encodes one at a time. Call stop() to finish; a running encode is re-queued.

    The checks of a finished encode (does it play, are its tracks right, naming its audio tracks) and
    the move into the library run on a thread of their own, one file at a time, so the next encode
    starts at once instead of waiting for them."""

    AWAY_WAIT = 60              # seconds between looks for a library drive that is gone
    LEFT_WAIT = 60              # seconds between tries to delete a raw file that was being read
    BLOCKED_WAIT = 60           # seconds before another try when Windows won't let HandBrakeCLI start

    def __init__(self, queue: EncodeQueue, cfg: Config, tools: Toolset, *,
                 on_progress: EncodeProgressFn | None = None, on_finished: Callable[[Job], None] | None = None,
                 exit_when_idle: bool = False, on_danish: Callable[[Job, str], None] | None = None):
        super().__init__(name="encoder", daemon=True)
        self.queue, self.cfg, self.tools = queue, cfg, tools
        self.on_progress, self.on_finished = on_progress, on_finished
        self.exit_when_idle = exit_when_idle
        self.batch: list[Job] = []          # finished since the queue was last empty (for the e-mail)
        # (not "_stop": threading.Thread has a method of that name, which join() calls on Python 3.12)
        self._stop_event = threading.Event()
        self.current: Job | None = None     # being encoded
        self._cancelled: set[str] = set()   # Cancel encoding was pressed for these while they ran
        self.waits_for = ""                 # "The next encode starts when ...", for the window
        self.checking: Job | None = None    # being checked and moved into the library
        self._left_at = 0.0                 # when left-over raw files are tried again
        self._look_at = 0.0                 # when the library drive is looked for again
        self._to_check: _queue_mod.Queue = _queue_mod.Queue()
        self._checker: threading.Thread | None = None
        from discrip import opensubs
        self.danish = opensubs.Finder(queue, cfg, tools, on_danish)

    def _raw_shared(self, job: Job) -> bool:
        """Does another encode that hasn't finished use the same raw file?"""
        return any(j is not job and j.id != job.id and j.status != DONE and Path(j.src) == Path(job.src)
                   for j in list(self.queue.jobs))

    @property
    def busy(self) -> bool:
        """Encoding, or a finished encode is still being checked or moved."""
        return self.current is not None or self._to_check.unfinished_tasks > 0

    def _all_done(self) -> None:
        """The queue just ran empty: the e-mail (if wanted)."""
        batch, self.batch = self.batch, []
        for job in batch:                   # folders kept while a disc was ripping
            if job.status == DONE:
                remove_raw_folder(self.queue, self.cfg, job)
        from discrip import mailer
        waiting = [j for j in self.queue.jobs if j.status not in (DONE, FAILED) and j not in batch]
        mailer.encodes_done(self.cfg, batch, mkvmerge=getattr(self.tools, "mkvmerge", None), waiting=waiting)

    def stop(self) -> None:
        self._stop_event.set()
        self.danish.stop()
        if self._checker is not None and self._checker.is_alive():
            self._to_check.put(None)             # the checks of the file in hand finish; then it ends
        with self.queue._changed:
            self.queue._changed.notify_all()

    def cancel(self, jobs: list[Job]) -> int:
        """Cancel encoding: stop these encodes, the running one or ones that wait. Their ripped files stay, and
        Retry failed starts them again. One that is already encoded is checked and filed as usual."""
        with self.queue._lock:
            n = self.queue.cancel_waiting(jobs)
            running = self.current is not None and any(job is self.current for job in jobs)
            if running:
                self._cancelled.add(self.current.id)
        if running:
            proc.terminate_side(proc.ENCODE)
        return n + running

    def _progress(self, job: Job, *how) -> None:
        if job.id in self._cancelled:                # cancelled just before HandBrake started
            raise handbrake.HandBrakeError(CANCELLED)
        if self.on_progress:
            self.on_progress(job, *how)

    @property
    def stopping(self) -> bool:
        return self._stop_event.is_set()

    def _done(self, job: Job) -> None:
        self.batch.append(job)
        if self.on_finished:
            self.on_finished(job)

    def _check_later(self, job: Job) -> None:
        if self._checker is None or not self._checker.is_alive():
            self._checker = threading.Thread(target=self._check_loop, name="encode-check", daemon=True)
            self._checker.start()
        self._to_check.put(job)

    def _check_loop(self) -> None:
        while True:
            job = self._to_check.get()
            if job is None:
                self._to_check.task_done()
                return
            self.checking = job
            try:
                self._finish(job)
            finally:
                job.step = None
                self.checking = None
                self._to_check.task_done()
                with self.queue._changed:
                    self.queue._changed.notify_all()

    def _finish(self, job: Job) -> None:
        try:
            from discrip import power
            with power.keep_awake(self.cfg.behavior.keep_awake):
                out = finish_job(job, self.cfg, self.tools, self._raw_shared, self.queue, lambda: self.stopping)
        except LibraryAway as exc:
            self.queue.update(job, status=PENDING, stage="encoded", away=True)
            log.warning("%s is encoded, but %s. DiscRip keeps the file in %s and moves it when the drive is back.",
                        job.label or Path(job.dst).name, exc, job.work)
            return
        except BaseException as exc:  # noqa: BLE001 - one job must never kill the worker
            if self.stopping and job.stage:
                self.queue.update(job, status=PENDING, stage="encoded")
                log.info("Checking %s was interrupted; it carries on next time.", job.label)
                return
            self.queue.update(job, status=FAILED, error=str(exc), finished=time.strftime("%Y-%m-%d %H:%M:%S"))
            kept = f" (raw file kept: {job.src})" if Path(job.src).exists() else ""
            log.error("Encode failed: %s: %s%s", job.label or Path(job.dst).name, exc, kept)
            self._done(job)
            return
        self.queue.update(job, status=DONE, dst=str(out), progress=1.0, stage="",
                          finished=time.strftime("%Y-%m-%d %H:%M:%S"))
        log.info("Done: %s", out)
        if job.move_to:                      # renamed just as it went into the library
            try:
                log.info("%s", move_output(self.queue, job, Path(job.move_to), None, job.move_levels))
            except OSError as exc:
                log.warning("Could not move %s to %s: %s", out, job.move_to, exc)
            self.queue.update(job, move_to="")
        remove_raw_folder(self.queue, self.cfg, job)
        if job.xxx == "wanted" and not job.part:     # the XXX warning before the film
            try:
                from discrip import xxx
                xxx.add_warning(self.cfg, self.tools, self.queue, job)
            except Exception as exc:  # noqa: BLE001 - the film stays as it is
                log.warning("Adding the XXX warning to %s failed: %s", job.label, exc)
        if job.part:                         # a film on two discs: one file once both are encoded
            try:
                from discrip import filmlength
                filmlength.join_when_complete(self.queue, self.cfg, self.tools, job)
            except Exception as exc:  # noqa: BLE001 - the parts stay playable as they are
                log.warning("Joining the parts of %s failed: %s", job.whole, exc)
        if job.kind == "movie" and job.disc_kind == "bluray" and job.part in (0, job.parts):
            try:
                from discrip import serverfilms
                said = serverfilms.remember_to_delete(self.cfg, Path(job.whole or job.dst), job.disc_kind)
                if said:
                    self.queue.update(job, reminder=said)
            except Exception as exc:  # noqa: BLE001 - only a reminder
                log.warning("Couldn't check for a DVD version of %s: %s", job.label, exc)
        from discrip import opensubs
        if job.danish == opensubs.DUE:       # Find Danish subtitles was pressed for it
            self.danish.kick()
        self._done(job)

    def _delete_left(self) -> None:
        """Raw files that were being read when their encode was done (the episode check reads them too): deleted once
        they are free (tried once a minute)."""
        left = [j for j in list(self.queue.jobs) if j.raw_left and j.status == DONE and j.delete_raw]
        if not left or time.monotonic() < self._left_at:
            return
        self._left_at = time.monotonic() + self.LEFT_WAIT
        for j in left:
            if not self._raw_shared(j) and _delete_raw(Path(j.src), again=True):
                self.queue.update(j, raw_left=False)
                remove_raw_folder(self.queue, self.cfg, j)

    def _library_back(self) -> None:
        """Encodes that wait for the library drive go on once it answers again (looked at once a minute)."""
        away = [j for j in list(self.queue.jobs) if j.away and j.status == PENDING]
        if not away or time.monotonic() < self._look_at:
            return
        from discrip import libcheck
        self._look_at = time.monotonic() + self.AWAY_WAIT
        for j in away:
            if libcheck.answers(Path(j.move_to or j.dst).parent):
                log.info("The library drive is back: %s is moved there", j.label or Path(j.dst).name)
                self.queue.update(j, away=False)

    def _another_way(self, job: Job, exc: BaseException) -> bool:
        """An encode that failed gets one more try by itself: a stuck one as it was, one the graphics card failed on
        with the processor. False when there is nothing else to try."""
        if not isinstance(exc, handbrake.HandBrakeError) or not Path(job.src).is_file():
            return False
        name = job.label or Path(job.dst).name
        if isinstance(exc, handbrake.StuckError) and not job.unstuck:
            self.queue.update(job, status=PENDING, work="", unstuck=True)
            log.warning("%s: %s. DiscRip starts it once more.", name, exc)
            return True
        try:
            preset = handbrake.load_preset(Path(job.preset_file), job.preset_name)
            room = shutil.disk_usage(Path(job.src).parent).free
        except (OSError, handbrake.HandBrakeError):
            return False
        if job.by_processor or not handbrake.processor_args(preset) or room < 1e9:
            return False                                     # no room: the processor would fail as well
        self.queue.update(job, status=PENDING, work="", by_processor=True)
        log.warning("%s: the graphics card couldn't encode it (%s). DiscRip encodes it again with the processor; that "
                    "takes longer.", name, str(exc).splitlines()[0])
        return True

    def run(self) -> None:
        try:
            clean_work_folder(self.queue, self.cfg)
        except Exception as exc:  # noqa: BLE001 - tidying up only
            log.debug("work folder not tidied: %s", exc)
        from discrip.translator import GPU
        told, blocked, waits = False, 0, False
        while not self._stop_event.is_set():
            if self.queue.disc_first and not self.cfg.behavior.encode_while_ripping:
                if not told and self.queue.next_pending():
                    log.info("Encoding starts when the disc is ripped (so it comes out sooner).")
                    told = True
                self.queue.wait_for_work(timeout=2.0)
                continue
            told = False
            self._library_back()
            self._delete_left()
            self.danish.kick()
            job = self.queue.next_pending(self.cfg.behavior.shortest_first)
            checking = self._to_check.unfinished_tasks > 0
            if job is None and self.batch and not self.queue.is_ripping and not checking:
                self._all_done()
            if job is None:
                self.waits_for = ""
                if self.exit_when_idle and not checking and not self.danish.busy:
                    return
                self.queue.wait_for_work(timeout=2.0)
                continue
            if job.stage and job.work and Path(job.work).is_file():     # encoded before: only its checks are left
                self.queue.update(job, status=RUNNING, error="", stage="encoded")
                self._check_later(job)
                continue
            if not GPU.start_encode():                   # subtitles are being translated on the graphics card
                if not waits:
                    log.info("The next encode starts when the subtitles are translated.")
                    waits = True
                self.waits_for = "the subtitles are translated"
                self.queue.wait_for_work(timeout=2.0)
                continue
            waits, self.waits_for = False, ""
            follow_show_folder(self.cfg, self.queue, job)
            with self.queue._lock:
                if job.status != PENDING:                # cancelled just now
                    GPU.end_encode()
                    continue
                self.current = job
                self.queue.update(job, status=RUNNING, attempts=job.attempts + 1, error="", stage="",
                                  started=time.strftime("%Y-%m-%d %H:%M:%S"))
            try:
                from discrip import power
                with power.keep_awake(self.cfg.behavior.keep_awake):
                    work = encode_job(job, self.cfg, self.tools, self._progress)
            except BaseException as exc:  # noqa: BLE001 - one job must never kill the worker
                self.current = job.step = None
                GPU.end_encode()
                if self._stop_event.is_set():
                    self.queue.update(job, status=PENDING, work="")
                    log.info("Encode of %s interrupted; it will resume next time.", job.label)
                    return
                if job.id in self._cancelled:
                    self._cancelled.discard(job.id)
                    self.queue.update(job, status=FAILED, error=CANCELLED, work="", started="")
                    log.info("Cancelled the encode of %s (the ripped file is kept: %s)",
                             job.label or Path(job.dst).name, job.src)
                    continue
                if isinstance(exc, proc.Blocked) and blocked < 5:
                    blocked += 1                  # Windows often lets it through a little later
                    self.queue.update(job, status=PENDING, work="", attempts=job.attempts - 1)
                    log.warning("%s: %s. DiscRip tries again in %d seconds.", job.label or Path(job.dst).name, exc,
                                self.BLOCKED_WAIT)
                    self._stop_event.wait(self.BLOCKED_WAIT)
                    continue
                blocked = 0
                if self._another_way(job, exc):
                    continue
                self.queue.update(job, status=FAILED, error=str(exc), work="",
                                  finished=time.strftime("%Y-%m-%d %H:%M:%S"))
                kept = f" (raw file kept: {job.src})" if Path(job.src).exists() else ""
                log.error("Encode failed: %s: %s%s", job.label or Path(job.dst).name, exc, kept)
                self._done(job)
                continue
            GPU.end_encode()
            blocked = 0
            self._cancelled.discard(job.id)              # it was done before Cancel could stop it
            self.queue.update(job, work=str(work), stage="encoded", progress=1.0)
            self.current = None
            self._check_later(job)
