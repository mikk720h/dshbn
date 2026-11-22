"""A 4-minute sample of the disc's main title, to check its subtitle tracks before the real rip.

Blu-rays are encrypted, so the subtitles can't be read from the disc itself: MakeMKV rips the
main title for a short while and is then stopped. MakeMKV only writes the start of an .mkv when it
finishes (until then the file begins with "This file was not properly finalized"), so a valid
MKV start is written over that placeholder; everything after it (track list, video, audio,
subtitles) is already real. mkvmerge, mkvextract and VLC can then read the sample.

While the rip runs MakeMKV keeps every forced-subtitle stream as a track of its own; it drops
the empty ones when it finishes. The sample's tracks are renumbered the way the real rip will
number them (tracks.kept_streams), so a pick made on the sample fits the real rip.
"""

from __future__ import annotations

import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from discrip import identify, makemkv, proc
from discrip.config import Config
from discrip.logsetup import log
from discrip.robot import Title
from discrip.selection import predict_tracks
from discrip.tools import Toolset

SAMPLE_SECONDS = 240           # how long MakeMKV saves (after it has opened the disc)
SKIP_OPENING = 90              # check moments start after this much of the sample (past the intro)
INFO_ID = b"\x15\x49\xa9\x66"


class SampleError(Exception):
    pass


def fix_partial_mkv(path: Path) -> bool:
    """Write a valid MKV start over MakeMKV's placeholder (in place). False if the file already
    starts properly or has no Info element to anchor on."""
    with open(path, "r+b") as fh:
        head = fh.read(65536)
        if head.startswith(b"\x1a\x45\xdf\xa3"):
            return False
        info = head.find(INFO_ID)
        ebml_body = (b"\x42\x86\x81\x01" b"\x42\xf7\x81\x01" b"\x42\xf2\x81\x04" b"\x42\xf3\x81\x08"
                     b"\x42\x82\x88matroska" b"\x42\x87\x81\x04" b"\x42\x85\x81\x02")
        ebml = b"\x1a\x45\xdf\xa3" + bytes((0x80 | len(ebml_body),)) + ebml_body
        segment = b"\x18\x53\x80\x67" + b"\x01\xff\xff\xff\xff\xff\xff\xff"        # size unknown
        void_len = info - len(ebml) - len(segment) - 9
        if info < 0 or void_len < 0:
            return False
        fh.seek(0)
        fh.write(ebml + segment + b"\xec\x01" + void_len.to_bytes(7, "big") + bytes(void_len))
    return True


def make_seekable(mkvmerge, path: Path) -> Path:
    """Rewrite the (header-fixed) sample with mkvmerge: a proper file with an index and a length, so
    VLC can jump around in it. Nothing is re-encoded. Returns the new file (or the old one if
    mkvmerge isn't there or fails)."""
    if mkvmerge is None:
        return path
    out = path.with_name(f"{path.stem}-sample.mkv")
    out.unlink(missing_ok=True)
    lines: list[str] = []
    rc = proc.stream(mkvmerge.cmd("-o", out, path), lines.append, split_cr=True, check=False)
    if rc not in (0, 1) or not out.is_file() or out.stat().st_size == 0:
        log.info("Couldn't make the sample seekable (mkvmerge exit code %s); using it as it is", rc)
        out.unlink(missing_ok=True)
        return path
    path.unlink(missing_ok=True)
    side = Path(str(path) + ".tracks.json")              # test stubs keep their track list beside the file
    side.unlink(missing_ok=True)
    return out


def final_numbers(title: Title, cfg: Config) -> list[int | None]:
    """For each subtitle track of the sample (in order): its number in the real rip, or None for a
    forced stream that the finished file folds away."""
    out, n = [], 0
    for d in predict_tracks(title, cfg.languages):
        if d.keep and d.stream.type == "subtitle":
            if d.merged:
                out.append(None)
            else:
                n += 1
                out.append(n)
    return out


def renumber(reports: list, numbers: list[int | None]) -> list:
    """Keep the sample's tracks that the real rip will have, numbered like the real rip. Each keeps
    its number in the sample file as .play_number (for VLC)."""
    if len(reports) != len(numbers):
        log.info("The sample has %d subtitle tracks, %d expected: showing them as they are", len(reports), len(numbers))
        return reports
    out = []
    for r, final in zip(reports, numbers):
        if final is None:
            continue
        r.play_number, r.number = r.number, final
        out.append(r)
    return out


@dataclass
class Sample:
    path: Path
    title: Title
    label: str
    numbers: list[int | None]


def sample_folder(cfg: Config) -> Path:
    return Path(cfg.paths.rip_dir) / ".discrip-sample"


def rip_sample(cfg: Config, tools: Toolset, source: str, seconds: float = SAMPLE_SECONDS,
               on_status=None) -> Sample:
    """Scan the disc, rip `seconds` of its longest title into a fresh sample folder, fix the file."""
    tools.require("makemkvcon")
    folder = sample_folder(cfg)
    shutil.rmtree(folder, ignore_errors=True)          # an older sample (VLC may have held it open)
    folder.mkdir(parents=True, exist_ok=True)
    say = on_status or (lambda text: None)
    with makemkv.language_rule(cfg, tools.makemkvcon) as extra:
        say("Reading the disc…")
        sc = identify.scan(cfg, tools.makemkvcon, source, extra)
        if not sc.info.titles:
            raise SampleError("No titles found on the disc")
        title = max(sc.info.titles, key=lambda t: t.duration)
        started: list[float] = []

        def progress(fraction: float, status: str) -> None:
            if fraction > 0 and not started:
                started.append(time.monotonic())
            if started:
                left = max(0, int(seconds - (time.monotonic() - started[0])))
                say(f"Ripping a {int(seconds // 60)}-minute sample of title {title.id}… {left} s left")

        def stopper() -> None:
            while not started or time.monotonic() - started[0] < seconds:
                if done.is_set():
                    return
                time.sleep(0.5)
            proc.terminate_matching("makemkvcon")

        done = threading.Event()
        threading.Thread(target=stopper, name="sample-stop", daemon=True).start()
        say("Starting MakeMKV…")
        try:
            makemkv.rip_title(tools.makemkvcon, sc.source, title, folder, 0, extra, on_progress=progress)
        except makemkv.MakeMKVError:
            pass                                       # stopped on purpose
        finally:
            done.set()
    files = sorted(folder.glob("*.mkv"), key=lambda p: p.stat().st_mtime)
    if not files or files[-1].stat().st_size == 0:
        raise SampleError("MakeMKV didn't write a sample (is the disc readable?)")
    path = files[-1]
    fix_partial_mkv(path)
    say("Making the sample seekable…")
    path = make_seekable(tools.mkvmerge, path)
    log.info("Sample of '%s' title %d: %s (%.0f MB)", sc.label, title.id, path.name, path.stat().st_size / 1e6)
    return Sample(path, title, sc.label, final_numbers(title, cfg))


def remove_sample(cfg: Config) -> None:
    shutil.rmtree(sample_folder(cfg), ignore_errors=True)
