"""The raw folder a disc rips into (in rip_dir), and cleaning it up when a rip doesn't finish.

Each rip gets a new folder with a small marker file in it while the rip runs. The marker names
the process and every title that finished ripping. Those files are kept: they are waiting in the
encode queue (or, with --no-encode, they are the result). Everything else, such as a half-ripped
title, is deleted when the rip is cancelled or fails, and the folder goes when nothing is left.

A rip that never got to clean up (DiscRip was killed, the PC lost power) leaves its marker
behind; the next rip finds it, sees that its process is gone, and cleans that folder the same way.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import threading
import time
from pathlib import Path

from discrip.logsetup import log
from discrip.naming import safe_name

MARKER = ".discrip-ripping"

_local = threading.local()


def create(rip_dir: Path, label: str) -> Path:
    """A new, empty folder per disc (rip_title spots its output as 'the new .mkv in the folder'),
    marked as being ripped into by this process."""
    base = safe_name(f"{label or 'disc'} {time.strftime('%Y%m%d-%H%M%S')}")
    rip_dir = Path(rip_dir)
    rip_dir.mkdir(parents=True, exist_ok=True)
    for n in range(1, 1000):
        path = rip_dir / (base if n == 1 else f"{base} {n}")
        try:
            path.mkdir()
        except FileExistsError:
            continue
        _write(path, {"pid": os.getpid(), "keep": []})
        stack = getattr(_local, "stack", None)
        if stack:
            stack[-1].append(path)          # the innermost tracking() block cleans it up
        return path
    raise FileExistsError(base)


def _read(folder: Path) -> dict | None:
    try:
        data = json.loads((folder / MARKER).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write(folder: Path, data: dict) -> None:
    try:
        (folder / MARKER).write_text(json.dumps(data), encoding="utf-8")
    except OSError as exc:
        log.debug("could not write the raw folder marker in %s: %s", folder, exc)


def keep(raw: Path) -> None:
    """A title finished ripping: its file stays if the rip stops later."""
    raw = Path(raw)
    data = _read(raw.parent)
    if data is None:
        return
    data["keep"] = list(dict.fromkeys([*data.get("keep", []), raw.name]))
    _write(raw.parent, data)


def forget(raw: Path) -> None:
    """A title that turned out wrong after all: deleted like a half file if the rip stops."""
    raw = Path(raw)
    data = _read(raw.parent)
    if data is not None:
        data["keep"] = [k for k in data.get("keep", []) if k != raw.name]
        _write(raw.parent, data)


def finish(folder: Path) -> None:
    """The rip ended normally: the folder is the encode queue's business now."""
    with contextlib.suppress(OSError):
        (Path(folder) / MARKER).unlink()


def clean(folder: Path, needed=()) -> None:
    """Delete everything in a raw folder except the titles that finished ripping and the files
    the encode queue still needs (`needed`); the folder itself goes when nothing is left."""
    folder = Path(folder)
    if not folder.is_dir():
        return
    data = _read(folder) or {}
    kept = set(data.get("keep", [])) | {Path(p).name for p in needed if Path(p).parent == folder}
    removed = 0
    for p in folder.iterdir():
        if p.name == MARKER or any(p.name == k or p.name.startswith(k + ".") for k in kept):
            continue                # a finished title, and files that belong to it ("x.mkv.tracks.json")
        try:
            shutil.rmtree(p) if p.is_dir() else p.unlink()
            removed += 1
        except OSError as exc:
            log.warning("Could not delete %s: %s", p, exc)
    left = [p for p in folder.iterdir() if p.name != MARKER]
    if not left:
        try:
            shutil.rmtree(folder)
            log.info("Rip did not finish: deleted its raw folder %s", folder)
        except OSError as exc:
            log.warning("Could not delete raw folder %s: %s", folder, exc)
        return
    finish(folder)                  # what is left is finished rips: the queue deletes them after encoding
    log.info("Rip did not finish: deleted %d unfinished file(s) in %s; kept %d finished title(s)%s",
             removed, folder, len(left), " for the encode queue" if needed else "")


def _needed(queue) -> list[str]:
    if queue is None:
        return []
    from discrip.jobqueue import DONE
    return [j.src for j in list(queue.jobs) if j.status != DONE]


@contextlib.contextmanager
def tracking(queue=None):
    """Around one disc's rip: the folders it creates are cleaned if the rip stops before it's
    done (cancelled, an error, Ctrl+C), and unmarked when it finishes."""
    stack = getattr(_local, "stack", None)
    if stack is None:
        stack = _local.stack = []
    mine: list[Path] = []
    stack.append(mine)
    try:
        yield
    except BaseException:
        for folder in mine:
            clean(folder, _needed(queue))
        raise
    else:
        for folder in mine:
            finish(folder)
    finally:
        stack.remove(mine)


def clean_stale(rip_dir: Path, queue=None) -> int:
    """Folders left by a rip whose process is gone (killed, crashed, power cut): cleaned like a
    cancelled rip. Folders of rips still running elsewhere are left alone. Returns how many."""
    from discrip.ripmark import pid_alive
    rip_dir = Path(rip_dir)
    if not rip_dir.is_dir():
        return 0
    n = 0
    for folder in rip_dir.iterdir():
        data = _read(folder) if folder.is_dir() else None
        if data is None:
            continue
        pid = int(data.get("pid") or 0)
        if pid == os.getpid() or pid_alive(pid):
            continue
        log.info("Found the raw folder of a rip that was stopped before it finished: %s", folder.name)
        clean(folder, _needed(queue))
        n += 1
    return n
