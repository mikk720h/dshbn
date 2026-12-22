"""Plain words for a disc MakeMKV can't open: a blank disc, a data disc, a music CD, or one that lies upside
down. Only looked at after the scan has failed, so a normal disc costs nothing extra."""

from __future__ import annotations

import subprocess
from pathlib import Path

from discrip import discid, proc
from discrip.logsetup import log
from discrip.robot import Drive

VIDEO_FOLDERS = {"video_ts", "bdmv", "hvdvd_ts", "bdav", "dvd_rtav"}
CHECK_IT = ("If there is a disc in it: is it the right way up (label up), clean and pushed onto the middle? "
            "A DVD drive also can't read a Blu-ray.")

# Windows' own burning tools know if a disc is blank. {letter} is one letter, so nothing to quote.
_BLANK = r"""
try {{
  foreach ($id in (New-Object -ComObject IMAPI2.MsftDiscMaster2)) {{
    $r = New-Object -ComObject IMAPI2.MsftDiscRecorder2
    $r.InitializeDiscRecorder($id)
    if ($r.VolumePathNames -contains '{letter}:\') {{
      $f = New-Object -ComObject IMAPI2.MsftDiscFormat2Data
      $f.Recorder = $r
      if ($f.MediaHeuristicallyBlank) {{ 'BLANK' }}
    }}
  }}
}} catch {{ }}
"""


def no_disc(drive_name: str) -> str:
    return f"No disc in {drive_name}. {CHECK_IT}"


def _names(root: Path) -> list[str] | None:
    """What lies at the top of the disc; None when Windows can't read it at all."""
    try:
        return sorted(p.name for p in Path(root).iterdir())
    except OSError:
        return None


def is_blank(letter: str) -> bool:
    script = _BLANK.format(letter=letter)
    try:
        res = proc.capture(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("blank disc check: %s", exc)
        return False
    return "BLANK" in (res.stdout or "")


def describe(names: list[str] | None, blank: bool) -> str:
    """What kind of disc it is, or "" when it looks like a film (then MakeMKV's own reason counts)."""
    if names and any(n.lower() in VIDEO_FOLDERS for n in names):
        return ""
    if blank:
        return "This is a blank disc: there is nothing on it to rip."
    if not names:
        return ""
    if all(n.lower().endswith(".cda") for n in names):
        return "This is a music CD. DiscRip only rips films and series on DVD and Blu-ray."
    if any(n.lower() == "audio_ts" for n in names):
        return ""                                        # a DVD whose film folder can't be seen: a bad read
    some = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    return f"This is a data disc, not a film: it holds {some}."


def explain(drive: Drive | None) -> str:
    """After a failed scan: what is in the drive, in plain words ("" = can't say). Windows only."""
    if not proc.IS_WINDOWS or drive is None:
        return ""
    try:
        letter = discid.pick_cdrom_letter(discid._windows_drives(), drive.device, drive.disc_name)
    except (OSError, AttributeError):
        return ""
    if not letter:
        return ""
    names = _names(Path(f"{letter}:\\"))
    return describe(names, blank=not names and is_blank(letter))
