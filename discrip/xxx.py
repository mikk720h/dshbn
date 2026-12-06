"""An XXX warning before a film: your own warning video ([behavior] xxx_warning_video), its card
held still with a burning countdown for xxx_warning_seconds (20 by default; 0 = the video as it is;
see countdown.py), joined
onto the start of the film's file, and " - XXX" after its name ("I Tyrens tegn (1974) - XXX.mkv",
also the file's own title).

The warning is encoded with the film's own HandBrake preset at the film's picture size, pixel shape
and frame rate, with the sound of the film's first audio track, so mkvmerge can append the film to
it without encoding the film again. The film's other audio tracks and its subtitles are kept,
moved later by the warning's length. The result is always an .mkv.

A film TMDB marks "adult" gets the warning by itself; the XXX warning button adds it to any film."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from discrip.logsetup import log

SUFFIX = " - XXX"
WANTED, DONE = "wanted", "done"

# mkvmerge's audio codec names -> HandBrake's encoder; other codecs (DTS, TrueHD, PCM) can't be made
# to match, so the warning is silent then and the film's sound starts after it
AUDIO_ENCODERS = {"AAC": "av_aac", "AC-3": "ac3", "E-AC-3": "eac3", "Opus": "opus", "FLAC": "flac24",
                  "MP3": "mp3"}
MIXDOWNS = {1: "mono", 2: "stereo", 6: "5point1", 8: "7point1"}


@dataclass
class Picture:
    width: int
    height: int
    par: str          # "359:360"
    fps: str          # "25.000"


def xxx_path(dst: Path) -> Path:
    """'Alien (1979).mp4' -> 'Alien (1979) - XXX.mkv' (unchanged stem when it already says XXX)."""
    stem = dst.stem if dst.stem.endswith(SUFFIX) else dst.stem + SUFFIX
    return dst.with_name(stem + ".mkv")


def warning_video(cfg) -> Path | None:
    p = getattr(cfg.behavior, "xxx_warning_video", "")
    return Path(p) if p and Path(p).is_file() else None


def looped(tools, src: Path, seconds: int, out: Path) -> Path:
    """The warning video repeated until it's at least `seconds` long (mkvmerge, nothing re-encoded);
    `src` itself when it's long enough already. HandBrake then stops at `seconds`."""
    import math
    from discrip import proc, verify
    p = verify.probe(src, tools.mkvmerge, getattr(tools, "ffprobe", None))
    length = p.duration if p and p.duration else 0
    if not length:                     # an .mp4 that doesn't say how long it is: an .mkv copy does
        r = proc.capture(tools.mkvmerge.cmd("-o", str(out), str(src)), timeout=600)
        p = verify.probe(out, tools.mkvmerge, None) if r.returncode < 2 and out.is_file() else None
        length = p.duration if p and p.duration else 0
        if not length:
            log.warning("The XXX warning video's length is unknown: it's used as it is")
            return src
        src_copy = out.with_name(out.stem + ".src" + out.suffix)
        os.replace(out, src_copy)
        src = src_copy
    if length >= seconds:
        return src
    args = ["-o", str(out), str(src)]
    for _ in range(math.ceil(seconds / length) - 1):
        args += ["+", str(src)]
    r = proc.capture(tools.mkvmerge.cmd(*args), timeout=600)
    return out if r.returncode < 2 and out.is_file() else src


def loop_files(loop: Path) -> list[Path]:
    """The loop and the .mkv copy `looped` may leave, to be deleted afterwards."""
    return [loop, loop.with_name(loop.stem + ".src" + loop.suffix)]


MIN_SECONDS = 5
RENDER_VERSION = 2          # bump when the countdown's look changes: cached warnings are built again


def warning_seconds(cfg) -> int:
    """The warning's length: 0 = your video exactly as it is, otherwise at least MIN_SECONDS."""
    s = int(getattr(cfg.behavior, "xxx_warning_seconds", 0) or 0)
    return 0 if s <= 0 else max(MIN_SECONDS, s)


def card_path(cfg, src: Path) -> Path:
    """Where the still of the warning video's card is kept."""
    import hashlib
    st = src.stat()
    key = hashlib.sha1(f"{src}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:12]
    return cfg.state_dir / "cache" / "xxx" / f"card-{key}.png"


def prepare_card(cfg) -> Path | None:
    """Take the still of the warning video's card, once. Must run in the window's (main) thread:
    Qt's video player hangs the window when it's used from the encode thread."""
    src = warning_video(cfg)
    if src is None or not warning_seconds(cfg):
        return None
    out = card_path(cfg, src)
    if out.is_file():
        return out
    try:
        from discrip import countdown
        card = countdown.grab_card(src)
        out.parent.mkdir(parents=True, exist_ok=True)
        if card is None or not card.save(str(out)):
            raise OSError("no picture came out of the video")
    except Exception as exc:  # noqa: BLE001 - the plain video still works
        log.warning("The XXX warning's card couldn't be taken from %s: %s", src.name, exc)
        return None
    return out


def warning_source(cfg, tools, src: Path) -> Path:
    """The warning to put before films: your card held still with a burning countdown, `seconds`
    long, built once and kept in DiscRip's cache. Your video as it is when the length is 0, or when
    the countdown can't be made (then logged)."""
    import hashlib
    seconds = warning_seconds(cfg)
    if not seconds:
        return src
    st = src.stat()
    key = hashlib.sha1(f"{src}|{st.st_size}|{st.st_mtime_ns}|{seconds}|{RENDER_VERSION}".encode()).hexdigest()[:12]
    folder = cfg.state_dir / "cache" / "xxx"
    out = folder / f"warning-{seconds}s-{key}.mkv"
    if out.is_file():
        return out
    folder.mkdir(parents=True, exist_ok=True)
    video, loop = folder / f".countdown-{key}.mp4", folder / f".sound-{key}.mkv"
    try:
        from PySide6.QtCore import QCoreApplication
        from discrip import countdown, proc
        if QCoreApplication.instance() is None:
            from PySide6.QtGui import QGuiApplication
            _app = QGuiApplication([])                  # noqa: F841 - the CLI: Qt needs one to draw
        import threading
        from PySide6.QtGui import QImage
        png = card_path(cfg, src)
        if not png.is_file() and threading.current_thread() is threading.main_thread():
            prepare_card(cfg)                           # the CLI: this is the main thread
        card = QImage(str(png)) if png.is_file() else None
        if card is None or card.isNull():
            raise OSError("the card's picture isn't ready (DiscRip takes it when it starts)")
        if not countdown.render(card, seconds, video):
            raise OSError("the countdown couldn't be drawn")
        sound = looped(tools, src, seconds, loop)       # your video's sound, repeated to the length
        r = proc.capture(tools.mkvmerge.cmd("-o", str(out), str(video), "-D", "-S", str(sound)), timeout=600)
        if r.returncode >= 2 or not out.is_file():
            raise OSError("mkvmerge couldn't add the sound")
        log.info("XXX warning built: your card held still with a %d-second countdown (%s)", seconds, out.name)
        return out
    except Exception as exc:  # noqa: BLE001 - the plain video still works
        out.unlink(missing_ok=True)
        log.warning("The XXX countdown couldn't be made (%s): your warning video is used as it is", exc)
        return src
    finally:
        video.unlink(missing_ok=True)
        for f in loop_files(loop):
            f.unlink(missing_ok=True)


def parse_picture(scan: str) -> Picture | None:
    """From HandBrake's scan: '+ size: 1920x1080, pixel aspect: 359/360, display aspect: 1.77, 25.000 fps'."""
    m = re.search(r"\+ size: (\d+)x(\d+), pixel aspect: (\d+)/(\d+), display aspect: [\d.]+, ([\d.]+) fps", scan)
    if not m:
        return None
    return Picture(int(m.group(1)), int(m.group(2)), f"{m.group(3)}:{m.group(4)}", m.group(5))


def warning_args(pic: Picture, audio: dict | None, seconds: int = 0) -> list[str]:
    """HandBrake options that make the warning look and sound like the film (on top of its preset),
    `seconds` long (0: as long as the video)."""
    args = ["--stop-at", f"seconds:{seconds}"] if seconds else []
    args += ["-f", "av_mkv", "--crop", "0:0:0:0", "--width", str(pic.width), "--height", str(pic.height),
            "--custom-anamorphic", "--pixel-aspect", pic.par, "--rate", pic.fps, "--cfr", "--subtitle", "none"]
    if audio:
        rate = audio.get("rate") or 48000
        args += ["--audio", "1", "--aencoder", audio["encoder"],
                 "--mixdown", MIXDOWNS.get(audio.get("channels") or 2, "stereo"),
                 "--arate", f"{rate / 1000:g}"]
    else:
        args += ["--audio", "none"]
    return args


def first_audio(tracks: list[dict]) -> dict | None:
    """The film's first audio track, if the warning's sound can be made to match it."""
    for t in tracks:
        if t.get("type") == "audio":
            enc = AUDIO_ENCODERS.get(t.get("codec", ""))
            if not enc:
                return None
            p = t.get("properties", {})
            return {"id": t["id"], "encoder": enc, "channels": p.get("audio_channels"),
                    "rate": p.get("audio_sampling_frequency"), "language": p.get("language") or "und"}
    return None


def join_args(out: Path, title: str, warning: Path, film: Path, tracks: list[dict], audio: dict | None,
              warning_ms: int) -> list[str]:
    """mkvmerge: the warning, the film's picture (and first sound) appended to it, then the film's
    other tracks moved later by the warning's length."""
    video = next((t for t in tracks if t.get("type") == "video"), None)
    vlang = (video or {}).get("properties", {}).get("language") or "und"
    args = ["-o", str(out), "--title", title, "--language", f"0:{vlang}"]
    if audio:
        args += ["--language", f"1:{audio['language']}"]
    args += [str(warning), "+", "-S", "-B", "-M"]
    args += ["-a", str(audio["id"])] if audio else ["-A"]
    args.append(str(film))
    rest_audio = [t["id"] for t in tracks if t.get("type") == "audio" and (not audio or t["id"] != audio["id"])]
    subs = [t["id"] for t in tracks if t.get("type") == "subtitles"]
    if rest_audio or subs:
        args += ["-D", "-B"]
        args += ["-a", ",".join(map(str, rest_audio))] if rest_audio else ["-A"]
        args += ["-s", ",".join(map(str, subs))] if subs else ["-S"]
        for tid in rest_audio + subs:
            args += ["--sync", f"{tid}:{warning_ms}"]
        args.append(str(film))
    return args


def add_warning(cfg, tools, queue, job) -> Path | None:
    """Join the warning onto a finished film. Returns the new file, or None (logged) when it can't."""
    from discrip import handbrake, proc, verify
    src = Path(job.dst)
    warn_src = warning_video(cfg)
    if warn_src is None:
        log.warning("%s: no XXX warning video (Settings → Behaviour, XXX warning video)", src.name)
        return None
    if getattr(tools, "mkvmerge", None) is None or getattr(tools, "handbrake", None) is None:
        log.warning("%s: the XXX warning needs HandBrakeCLI and MKVToolNix", src.name)
        return None
    if not src.is_file():
        log.warning("%s: the film's file isn't there, so the XXX warning can't be added", src.name)
        return None
    log.info("Adding the XXX warning to %s", src.name)
    scan = proc.capture(tools.handbrake.cmd("--scan", "-i", src), timeout=600)
    pic = parse_picture((scan.stdout or "") + (scan.stderr or ""))
    info = proc.capture(tools.mkvmerge.cmd("-J", src), timeout=300)
    try:
        tracks = json.loads(info.stdout or "{}").get("tracks", [])
    except ValueError:
        tracks = []
    if pic is None or not tracks:
        log.warning("%s: couldn't read the film's picture size and tracks; no XXX warning added", src.name)
        return None
    audio = first_audio(tracks)
    warn = src.with_name(f".{src.stem}.xxx-warning.mkv")
    tmp = src.with_name(f".{src.stem}.xxx-joining.mkv")
    new = xxx_path(src)
    seconds = warning_seconds(cfg)
    try:
        source = warning_source(cfg, tools, warn_src)
        if source == warn_src:
            seconds = 0                                  # the video as it is: its own length
        cmd = handbrake.build_command(tools.handbrake, Path(job.preset_file), job.preset_name, source, warn,
                                      warning_args(pic, audio, seconds))
        r = proc.capture(cmd, timeout=1800)
        if r.returncode != 0 or not warn.is_file():
            raise OSError("HandBrake couldn't encode the warning video")
        wprobe = verify.probe(warn, tools.mkvmerge, getattr(tools, "ffprobe", None))
        warn_ms = int(round((wprobe.duration if wprobe and wprobe.duration else 0) * 1000))
        if not warn_ms:
            raise OSError("the encoded warning video has no length")
        r = proc.capture(tools.mkvmerge.cmd(*join_args(tmp, new.stem, warn, src, tracks, audio, warn_ms)),
                         timeout=3 * 3600)
        if r.returncode >= 2 or not tmp.is_file():
            raise OSError((r.stdout or r.stderr or "mkvmerge failed").strip().splitlines()[-1])
        film = verify.probe(src, tools.mkvmerge, getattr(tools, "ffprobe", None))
        joined = verify.probe(tmp, tools.mkvmerge, getattr(tools, "ffprobe", None))
        if film and joined and film.duration and joined.duration \
                and abs(joined.duration - film.duration - warn_ms / 1000) > 5:
            raise OSError(f"the joined file is {joined.duration:.0f} s, expected "
                          f"{film.duration + warn_ms / 1000:.0f} s")
    except (OSError, ValueError) as exc:
        tmp.unlink(missing_ok=True)
        log.warning("Could not add the XXX warning to %s: %s (the film is unchanged)", src.name, exc)
        return None
    finally:
        warn.unlink(missing_ok=True)
    os.replace(tmp, new)
    if new != src:
        src.unlink(missing_ok=True)
    queue.update(job, dst=str(new), label=new.stem, xxx=DONE)
    log.info("XXX warning added: %s", new)
    return new
