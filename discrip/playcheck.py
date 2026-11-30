"""Does the finished file play? VLC decodes a moment near the start, in the middle and near the end
of an encode before its raw rip is deleted, so a file that's broken partway is caught while the
rip can still be encoded again."""

from __future__ import annotations

import subprocess
import tempfile
import zlib
from collections.abc import Callable
from pathlib import Path

from discrip.logsetup import log

EDGE = 30            # seconds in from the start and the end (a fade to black is still a picture)


def points(duration: float) -> list[tuple[str, float]]:
    """[(where, seconds)]: near the start, the middle and near the end."""
    edge = min(EDGE, duration * 0.05)
    return [("the start", edge), ("the middle", duration / 2), ("the end", max(edge, duration - edge))]


def check_plays(path: Path, duration: float | None, vlc: str | None = None,
                grab: Callable[[float], list] | None = None) -> list[str] | None:
    """The places the file shows no picture (['the middle']); [] when it plays everywhere; None when
    it couldn't be checked (no VLC, too short to tell). `grab(at) -> pixels` replaces VLC in tests."""
    if not duration or duration < 20:
        return None
    if grab is None:
        from discrip import vlcplay
        vlc = vlc or vlcplay.find_vlc()
        if not vlc:
            log.info("%s: playback check skipped (install VLC to have each encode played before the raw "
                     "rip is deleted)", Path(path).name)
            return None
    from discrip.bwcheck import _vlc_frame
    bad = []
    with tempfile.TemporaryDirectory(prefix="discrip-play-") as tmp:
        for where, at in points(duration):
            try:
                pixels = grab(at) if grab else _vlc_frame(vlc, path, at, Path(tmp))
            except (OSError, ValueError, subprocess.SubprocessError, zlib.error) as exc:
                log.debug("playback check at %s: %s", where, exc)
                pixels = []
            if not pixels:
                bad.append(where)
    if bad:
        log.warning("%s: no picture at %s", Path(path).name, ", ".join(bad))
    else:
        log.info("%s: plays at the start, the middle and the end", Path(path).name)
    return bad
