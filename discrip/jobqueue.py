"""Persistent encode queue (queue.json) and the worker that runs it.

Jobs survive restarts: on start-up any job left 'running' goes back to 'pending', and an
encode interrupted by Ctrl+C / closing the app is re-queued rather than marked failed.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from discrip import handbrake, tracknames, verify
from discrip.config import Config
from discrip.logsetup import log
from discrip.naming import unique_path
from discrip.tools import Toolset

PENDING, RUNNING, DONE, FAILED, HELD = "pending", "running", "done", "failed", "held"


@dataclass
class Job:
    src: str                      # raw MKV from MakeMKV
    dst: str                      # final file (or a staging file while naming is held for review)
    preset_file: str
    preset_name: str
    expected_duration: int | None = None
    delete_raw: bool = True
    label: str = ""               # what to show in lists, e.g. "Alien (1979)" or "Matador S01E03"
    kind: str = "movie"           # movie | episode | extra
    flag: str = ""                # e.g. "several cuts ripped, check which is right"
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
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    status: str = PENDING
    error: str = ""
    attempts: int = 0
    created: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))
    started: str = ""             # when the encode began (for "encoded in 18 min")
    finished: str = ""
    progress: float = 0.0         # not persisted meaningfully; for UIs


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
            self.save()
            self._changed.notify_all()
        log.info("Queued encode: %s", job.label or Path(job.dst).name)
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return next((j for j in self.jobs if j.id == job_id), None)

    def update(self, job: Job, **changes) -> None:
        with self._lock:
            for k, v in changes.items():
                setattr(job, k, v)
            self.save()
            self._changed.notify_all()

    def next_pending(self) -> Job | None:
        with self._lock:
            return next((j for j in self.jobs if j.status == PENDING), None)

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
                j.status, j.error = PENDING, ""
            self.save()
            self._changed.notify_all()
            return len(failed)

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
        _remove_empty_dirs(old.parent, cleanup_levels)
    queue.update(job, dst=str(new_dst), **({"label": label} if label is not None else {}))
    return f"{label or job.label}: {new_dst}"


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
    return move_output(queue, job, folder / f"{new_name}{old.suffix}", label=new_name,
                       cleanup_levels=1 if own_folder else 0)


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


def run_job(job: Job, cfg: Config, tools: Toolset, on_progress: EncodeProgressFn | None = None,
            shared: Callable[[Job], bool] | None = None) -> Path:
    """Encode + verify + move into place + delete the raw file (not when `shared(job)` says another
    waiting encode uses the same raw file). Raises on failure."""
    src, dst = Path(job.src), Path(job.dst)
    if not src.is_file():
        raise handbrake.HandBrakeError(f"raw file is gone: {src}")
    tools.require("handbrake")
    langs = cfg.languages.with_extra(job.extra_languages)
    ext = dst.suffix.lstrip(".").lower() or cfg.handbrake.output_ext      # the file type this job writes
    extra = handbrake.prepare(Path(job.preset_file), job.preset_name, langs, ext,
                              cfg.handbrake.force_language_override)
    if job.audio_tracks is not None or job.subtitle_tracks is not None:
        preset = handbrake.load_preset(Path(job.preset_file), job.preset_name)
        extra = handbrake.track_args(extra, job.audio_tracks, job.subtitle_tracks, preset)
    if _black_and_white(job, cfg, src):
        extra = [*extra, "--grayscale"]
    target = unique_path(dst)
    if target != dst:
        log.warning("%s already exists; writing %s instead", dst.name, target.name)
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
    out = handbrake.encode(tools.handbrake, Path(job.preset_file), job.preset_name, src, target, extra, cb)
    covered = clock["f"] - (clock["f0"] or 0.0)
    if covered > 0.5 and job.expected_duration and clock["busy"] > 0:
        record_speed(cfg.state_dir, job.preset_name, clock["busy"] / (covered * job.expected_duration))

    # Verify before the raw file may be deleted.
    if out.stat().st_size == 0:
        raise handbrake.HandBrakeError(f"{out.name} is empty")
    tolerance = max(5.0, (job.expected_duration or 0) * 0.005)
    try:
        verify.verify_file(out, langs, tools.mkvmerge, tools.ffprobe, "encoded file",
                           job.expected_duration, tolerance)
    except verify.VerifyError:
        bad = out.with_name(out.stem + ".CHECK-ME" + out.suffix)
        os.replace(out, bad)
        raise
    if cfg.behavior.check_playback:                    # plays at the start, middle and end?
        from discrip import playcheck
        probed = verify.probe(out, tools.mkvmerge, tools.ffprobe)    # the file's own length, not the disc's
        bad = playcheck.check_plays(out, (probed.duration if probed else None) or job.expected_duration)
        if bad:
            broken = out.with_name(out.stem + ".CHECK-ME" + out.suffix)
            os.replace(out, broken)
            raise verify.VerifyError(f"{out.name} shows no picture at {', '.join(bad)} (kept as {broken.name}; "
                                     f"the raw rip is kept: Retry encodes it again)")
    tracknames.name_audio_tracks(tools.mkvmerge, out, job.original_language)   # "English AAC 5.1 (dub)"
    if job.title_tag:
        tracknames.set_file_title(tools.mkvmerge, out, job.title_tag)
    if job.subtitle_tracks:                                # a subtitle picked on purpose: make sure it has lines
        _check_subtitles_not_empty(job, tools, out)
    if job.delete_raw:
        if shared is not None and shared(job):
            log.warning("Kept raw file %s: another waiting encode uses it too", src.name)
        else:
            _delete_raw(src)
    return out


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
    if not cfg.handbrake.grayscale_for_bw or job.kind not in ("movie", "episode"):
        return False
    key = f"{job.disc_key}:{job.kind}" if job.disc_key and job.kind == "episode" else str(src)
    if key not in _bw_by_disc:
        from discrip import bwcheck
        _bw_by_disc[key] = bwcheck.is_black_and_white(src, job.expected_duration)
    return bool(_bw_by_disc[key])


def _check_subtitles_not_empty(job: Job, tools: Toolset, out: Path) -> None:
    from discrip import subcheck
    counts = subcheck.line_counts(tools.mkvmerge, out)
    empty = [n for n, c in (counts or {}).items() if c == 0]
    if empty:
        note = f"subtitle {', '.join(map(str, empty))} is empty in the finished file"
        log.warning("%s: %s (check it with File > Check subtitles)", out.name, note)
        job.flag = f"{job.flag}; {note}" if job.flag else note


def _delete_raw(src: Path) -> None:
    try:
        src.unlink()
        log.info("Deleted raw file %s", src.name)
        parent = src.parent
        if parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
    except OSError as exc:
        log.warning("Could not delete raw file %s: %s", src, exc)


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
    """Runs queued encodes one at a time. Call stop() to finish; a running encode is re-queued."""

    def __init__(self, queue: EncodeQueue, cfg: Config, tools: Toolset, *,
                 on_progress: EncodeProgressFn | None = None, on_finished: Callable[[Job], None] | None = None,
                 exit_when_idle: bool = False):
        super().__init__(name="encoder", daemon=True)
        self.queue, self.cfg, self.tools = queue, cfg, tools
        self.on_progress, self.on_finished = on_progress, on_finished
        self.exit_when_idle = exit_when_idle
        self.batch: list[Job] = []          # finished since the queue was last empty (for the e-mail)
        self._stop = threading.Event()
        self.current: Job | None = None

    def _raw_shared(self, job: Job) -> bool:
        """Does another encode that hasn't finished use the same raw file?"""
        return any(j is not job and j.id != job.id and j.status != DONE and Path(j.src) == Path(job.src)
                   for j in list(self.queue.jobs))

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
        self._stop.set()
        with self.queue._changed:
            self.queue._changed.notify_all()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def run(self) -> None:
        told = False
        while not self._stop.is_set():
            if self.queue.is_ripping and not self.cfg.behavior.encode_while_ripping:
                if not told and self.queue.next_pending():
                    log.info("Encoding starts when the disc is ripped (so it comes out sooner).")
                    told = True
                self.queue.wait_for_work(timeout=2.0)
                continue
            told = False
            job = self.queue.next_pending()
            if job is None and self.batch and not self.queue.is_ripping:
                self._all_done()
            if job is None:
                if self.exit_when_idle:
                    return
                self.queue.wait_for_work(timeout=2.0)
                continue
            self.current = job
            self.queue.update(job, status=RUNNING, attempts=job.attempts + 1, error="",
                              started=time.strftime("%Y-%m-%d %H:%M:%S"))
            try:
                from discrip import power
                with power.keep_awake(self.cfg.behavior.keep_awake):
                    out = run_job(job, self.cfg, self.tools, self.on_progress, self._raw_shared)
            except BaseException as exc:  # noqa: BLE001 - one job must never kill the worker
                if self._stop.is_set():
                    self.queue.update(job, status=PENDING)
                    log.info("Encode of %s interrupted; it will resume next time.", job.label)
                    return
                self.queue.update(job, status=FAILED, error=str(exc), finished=time.strftime("%Y-%m-%d %H:%M:%S"))
                kept = f" (raw file kept: {job.src})" if Path(job.src).exists() else ""
                log.error("Encode failed: %s: %s%s", job.label or Path(job.dst).name, exc, kept)
            else:
                self.queue.update(job, status=DONE, dst=str(out), progress=1.0,
                                  finished=time.strftime("%Y-%m-%d %H:%M:%S"))
                log.info("Done: %s", out)
                if job.move_to:                      # renamed while it was encoding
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
            finally:
                self.current = None
                self.batch.append(job)
                if self.on_finished:
                    self.on_finished(job)
