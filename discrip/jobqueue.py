"""Persistent encode queue (queue.json) and the worker that runs it.

Jobs survive restarts: on start-up any job left 'running' goes back to 'pending', and an
encode interrupted by Ctrl+C / closing the app is re-queued rather than marked failed.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from discrip import handbrake, verify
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
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    status: str = PENDING
    error: str = ""
    attempts: int = 0
    created: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))
    finished: str = ""
    progress: float = 0.0         # not persisted meaningfully; for UIs


class EncodeQueue:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._changed = threading.Condition(self._lock)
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
            if not any(j.status == PENDING for j in self.jobs):
                self._changed.wait(timeout)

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

    def clear_done(self) -> int:
        with self._lock:
            before = len(self.jobs)
            self.jobs = [j for j in self.jobs if j.status != DONE]
            self.save()
            return before - len(self.jobs)


# --------------------------------------------------------------------------- running jobs

EncodeProgressFn = Callable[[Job, float, str, float | None], None]


def run_job(job: Job, cfg: Config, tools: Toolset, on_progress: EncodeProgressFn | None = None) -> Path:
    """Encode + verify + move into place + delete the raw file. Raises on failure."""
    src, dst = Path(job.src), Path(job.dst)
    if not src.is_file():
        raise handbrake.HandBrakeError(f"raw file is gone: {src}")
    tools.require("handbrake")
    extra = handbrake.prepare(Path(job.preset_file), job.preset_name, cfg.languages, cfg.handbrake.output_ext,
                              cfg.handbrake.force_language_override)
    if job.audio_tracks is not None or job.subtitle_tracks is not None:
        preset = handbrake.load_preset(Path(job.preset_file), job.preset_name)
        extra = handbrake.track_args(extra, job.audio_tracks, job.subtitle_tracks, preset)
    target = unique_path(dst)
    if target != dst:
        log.warning("%s already exists; writing %s instead", dst.name, target.name)
    cb = (lambda f, s, eta: on_progress(job, f, s, eta)) if on_progress else None
    out = handbrake.encode(tools.handbrake, Path(job.preset_file), job.preset_name, src, target, extra, cb)

    # Verify before the raw file may be deleted.
    if out.stat().st_size == 0:
        raise handbrake.HandBrakeError(f"{out.name} is empty")
    tolerance = max(5.0, (job.expected_duration or 0) * 0.005)
    try:
        verify.verify_file(out, cfg.languages, tools.mkvmerge, tools.ffprobe, "encoded file",
                           job.expected_duration, tolerance)
    except verify.VerifyError:
        bad = out.with_name(out.stem + ".CHECK-ME" + out.suffix)
        os.replace(out, bad)
        raise
    if job.delete_raw:
        _delete_raw(src)
    return out


def _delete_raw(src: Path) -> None:
    try:
        src.unlink()
        log.info("Deleted raw file %s", src.name)
        parent = src.parent
        if parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
    except OSError as exc:
        log.warning("Could not delete raw file %s: %s", src, exc)


class EncodeWorker(threading.Thread):
    """Runs queued encodes one at a time. Call stop() to finish; a running encode is re-queued."""

    def __init__(self, queue: EncodeQueue, cfg: Config, tools: Toolset, *,
                 on_progress: EncodeProgressFn | None = None, on_finished: Callable[[Job], None] | None = None,
                 exit_when_idle: bool = False):
        super().__init__(name="encoder", daemon=True)
        self.queue, self.cfg, self.tools = queue, cfg, tools
        self.on_progress, self.on_finished = on_progress, on_finished
        self.exit_when_idle = exit_when_idle
        self._stop = threading.Event()
        self.current: Job | None = None

    def stop(self) -> None:
        self._stop.set()
        with self.queue._changed:
            self.queue._changed.notify_all()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def run(self) -> None:
        while not self._stop.is_set():
            job = self.queue.next_pending()
            if job is None:
                if self.exit_when_idle:
                    return
                self.queue.wait_for_work(timeout=2.0)
                continue
            self.current = job
            self.queue.update(job, status=RUNNING, attempts=job.attempts + 1, error="")
            try:
                out = run_job(job, self.cfg, self.tools, self.on_progress)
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
            finally:
                self.current = None
                if self.on_finished:
                    self.on_finished(job)
