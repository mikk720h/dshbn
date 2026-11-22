"""Play a moment of a file in VLC with a chosen subtitle (and audio) track, for checking subtitles.

VLC is started on its own (not tracked as a DiscRip child), so closing DiscRip leaves it open.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from discrip.logsetup import log

LEAD_IN = 2.0          # start a little before the line, so it is heard in context
LENGTH = 12.0          # seconds to play


def find_vlc() -> str | None:
    """vlc.exe from the usual install folders or the registry (Windows), or `vlc` on the PATH."""
    if sys.platform == "win32":
        candidates = [Path(os.environ.get(v, d)) / "VideoLAN" / "VLC" / "vlc.exe"
                      for v, d in (("ProgramFiles", r"C:\Program Files"),
                                   ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                                   ("ProgramW6432", r"C:\Program Files"))]
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\VideoLAN\VLC") as key:
                candidates.insert(0, Path(winreg.QueryValueEx(key, "InstallDir")[0]) / "vlc.exe")
        except OSError:
            pass
        found = next((c for c in candidates if c.is_file()), None)
        if found:
            return str(found)
    return shutil.which("vlc")


def moment_command(vlc: str, path: Path, start: float, subtitle: int | None, audio: int | None = None,
                   length: float = LENGTH) -> list[str]:
    """subtitle/audio: 1-based track numbers among the file's subtitle/audio tracks (VLC counts from 0)."""
    begin = max(0.0, start - LEAD_IN)
    cmd = [vlc, f"--start-time={begin:.2f}", f"--stop-time={begin + length:.2f}", "--play-and-exit",
           "--no-one-instance"]
    if subtitle is not None:
        cmd.append(f"--sub-track={subtitle - 1}")
    if audio is not None:
        cmd.append(f"--audio-track={audio - 1}")
    return cmd + [str(path)]


def play_file(vlc: str, path: Path, subtitle: int | None, audio: int | None = None) -> bool:
    """The whole file in VLC (to scrub through it) with this subtitle and audio track."""
    return play_moment(vlc, path, LEAD_IN, subtitle, audio, whole=True)


def play_moment(vlc: str, path: Path, start: float, subtitle: int | None, audio: int | None = None,
                whole: bool = False) -> bool:
    cmd = moment_command(vlc, path, start, subtitle, audio)
    if whole:                                   # no stop, no auto-close: free to jump around
        cmd = [a for a in cmd if not a.startswith(("--stop-time", "--start-time")) and a != "--play-and-exit"]
    try:
        kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" \
            else {"start_new_session": True}
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         **kwargs)
        return True
    except OSError as exc:
        log.warning("Couldn't start VLC: %s", exc)
        return False
