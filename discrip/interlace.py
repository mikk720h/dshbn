"""Interlaced and telecined DVDs: smoother motion on the discs that need it, and no change on the rest.

Many DVDs of old TV shows are interlaced (each picture is two half-pictures, which shows as thin comb
lines when something moves), and many NTSC DVDs are "telecined" (a 24-frames film stretched to 30 by
repeating half-pictures). A preset without a deinterlace filter keeps those combs in the encode.

For a DVD rip (standard-definition MPEG-2), DiscRip asks HandBrake to look at every frame
(--comb-detect) and to fix only the ones with comb lines (--decomb); an NTSC DVD also gets
--detelecine, which puts telecined film back to its 24 whole frames and leaves everything else
alone. A progressive DVD comes out exactly as before, and so does every Blu-ray. A preset that
already has a deinterlace or detelecine filter is left as you made it."""

from __future__ import annotations

import json
from pathlib import Path

from discrip import proc
from discrip.logsetup import log
from discrip.tools import Tool

SD_HEIGHT = 576                   # DVDs are 720×576 (PAL) or 720×480 (NTSC); a Blu-ray is taller


def preset_has_filter(preset: dict) -> bool:
    """The preset deinterlaces or detelecines already."""
    deint = str(preset.get("PictureDeinterlaceFilter") or "off").lower()
    detel = str(preset.get("PictureDetelecine") or "off").lower()
    return deint not in ("off", "") or detel not in ("off", "")


def video_of(path: Path, mkvmerge: Tool | None) -> tuple[int, float] | None:
    """(height, frames per second) of the file's first video track, from mkvmerge -J; None without it."""
    if mkvmerge is None:
        return None
    try:
        res = proc.capture(mkvmerge.cmd("-J", path), timeout=120)
        data = json.loads(res.stdout) if res.returncode in (0, 1) else {}
    except (OSError, ValueError) as exc:
        log.debug("interlace check: mkvmerge -J %s: %s", path, exc)
        return None
    for t in data.get("tracks") or []:
        if t.get("type") != "video":
            continue
        props = t.get("properties") or {}
        try:
            height = int(str(props.get("pixel_dimensions", "")).split("x")[1])
        except (IndexError, ValueError):
            return None
        ns = props.get("default_duration") or 0           # one frame (or field), in nanoseconds
        fps = 1e9 / ns if ns else 0.0
        return height, fps
    return None


def filters(height: int, fps: float) -> list[str]:
    """HandBrake's filters for a video of this height and frame rate (see the module's note)."""
    if not height or height > SD_HEIGHT:
        return []
    out = ["--comb-detect", "--decomb"]
    ntsc = height <= 480 or 29 <= fps <= 30.1 or 59 <= fps <= 60.1
    if ntsc:
        out = ["--detelecine", *out]
    return out


def args_for(src: Path, preset: dict, mkvmerge: Tool | None) -> list[str]:
    """The extra HandBrake arguments for this rip; [] for a Blu-ray, a preset with its own filter, or
    when the file can't be looked at."""
    if preset_has_filter(preset):
        return []
    video = video_of(src, mkvmerge)
    if video is None:
        return []
    out = filters(*video)
    if out:
        log.info("%s is a DVD picture (%d lines%s): HandBrake fixes the interlaced%s frames it finds "
                 "and leaves the rest as they are", Path(src).name, video[0],
                 f", {video[1]:.2f} fps" if video[1] else "", " and telecined" if "--detelecine" in out else "")
    return out
