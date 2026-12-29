"""A read test of at most half a minute before a disc is ripped: a little is read from many places spread over
the disc's video. A dirty or scratched disc shows it now, instead of an hour into the rip."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from discrip.logsetup import log

SPOTS = 24
SPOT_BYTES = 1024 * 1024
LIMIT = 30.0             # seconds for the whole test
SLOW = 4.0               # seconds for one spot: the drive had to read it again and again
SMALLEST = 20 * 1024 * 1024       # files smaller than this (menus) aren't tested
QUICK_NO = 0.4           # a "no" this fast isn't a scratch: the drive won't let copy-protected parts be read this way


@dataclass
class ReadTest:
    spots: int = 0
    bad: list[float] = field(default_factory=list)       # where on the disc, 0..1: not read, or only slowly
    files: set[str] = field(default_factory=set)          # the disc's files with a bad spot ("00800.M2TS")
    seconds: float = 0.0
    told: bool = True                                    # False: the test says nothing about this disc

    @property
    def ok(self) -> bool:
        return not self.told or not self.bad


def video_files(mount: Path | None) -> list[tuple[Path, int]]:
    """The disc's big video files with their sizes, in disc order."""
    if mount is None:
        return []
    for folder, ending in (("VIDEO_TS", ".vob"), ("BDMV/STREAM", ".m2ts")):
        try:
            files = [(p, p.stat().st_size) for p in sorted((Path(mount) / folder).iterdir())
                     if p.suffix.lower() == ending]
        except OSError:
            continue
        return [(p, size) for p, size in files if size >= SMALLEST]
    return []


def places(files: list[tuple[Path, int]], spots: int = SPOTS) -> list[tuple[Path, int, float]]:
    """(file, offset, how far into the disc's video) for `spots` places, evenly spread."""
    total = sum(size for _, size in files)
    out = []
    for i in range(spots if total else 0):
        at = int(total * (i + 0.5) / spots)
        share = at / total
        for path, size in files:
            if at < size:
                out.append((path, min(at, max(0, size - SPOT_BYTES)) // 2048 * 2048, share))
                break
            at -= size
    return out


def _read(path: Path, offset: int) -> None:
    with open(path, "rb", buffering=0) as fh:
        fh.seek(offset)
        left = SPOT_BYTES
        while left > 0:
            got = fh.read(min(left, 256 * 1024))
            if not got:
                break
            left -= len(got)


def run(mount: Path | None, on_progress=None, cancelled=lambda: False, limit: float = LIMIT, read=_read) -> ReadTest:
    """Never raises. A spot the drive hangs on counts as bad; the test stops when its time is up."""
    todo = places(video_files(mount))
    if not todo:
        return ReadTest(told=False)
    bad_files: set[str] = set()
    began, results = time.monotonic(), []               # results: (share, seconds, error)
    now: dict = {}
    stop = threading.Event()

    def work():
        for path, offset, share in todo:
            if stop.is_set():
                return
            now.update(share=share, since=time.monotonic(), file=path.name.upper())
            try:
                read(path, offset)
                error = False
            except OSError as exc:
                log.debug("read test at %.0f%%: %s", share * 100, exc)
                error = True
            took = time.monotonic() - now["since"]
            if error or took >= SLOW:
                bad_files.add(path.name.upper())
            results.append((share, took, error))
            now.pop("share", None)
    t = threading.Thread(target=work, name="read-test", daemon=True)
    t.start()
    while t.is_alive() and time.monotonic() - began < limit and not cancelled():
        if on_progress:
            on_progress(min(1.0, len(results) / len(todo)), "A quick read test of the disc")
        t.join(0.1)
    stop.set()
    done, stuck = list(results), now.get("share") if t.is_alive() else None
    out = ReadTest(len(done) + (stuck is not None), seconds=time.monotonic() - began)
    out.bad = [share for share, seconds, error in done if error or seconds >= SLOW]
    if stuck is not None and time.monotonic() - now.get("since", began) >= SLOW:
        out.bad.append(stuck)
        bad_files.add(now.get("file", ""))
    out.files = {f for f in bad_files if f}
    refused = sum(1 for _, seconds, error in done if error and seconds < QUICK_NO)
    if not done or refused > len(done) / 2:              # copy protection, not dirt
        out.told = not done and bool(out.bad)
    return out


def last(titles: list, files: set[str], part_of=lambda t: t) -> list:
    """The titles with a bad spot after all the others, so the rest is safe before the hard one is tried. `files`: the
    disc's files with a bad spot; `part_of(title)`: the title on the disc it is a piece of."""
    if not files or len(titles) < 2:
        return list(titles)
    from discrip import dvdifo

    def bad(t) -> bool:
        whole = part_of(t)
        vts = dvdifo.title_set(whole)
        names = {f"{n:05d}.M2TS" for n in whole.segments} | {str(whole.source_file).upper()}
        return bool(names & files) or (vts is not None and any(f.startswith(f"VTS_{vts:02d}_") for f in files))
    return sorted(titles, key=bad)


def where(bad: list[float]) -> str:
    """'near the start and near the end of the disc'."""
    names = [n for n, low, high in (("the start", 0, 1 / 3), ("the middle", 1 / 3, 2 / 3), ("the end", 2 / 3, 1.01))
             if any(low <= b < high for b in bad)]
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)
