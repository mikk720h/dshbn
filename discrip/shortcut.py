"""A "Start DiscRip" file with DiscRip's icon. Windows shows no icon of its own on a .bat file, and a shortcut
holds the full path of what it starts, so it can't come ready-made from GitHub: DiscRip makes one for the PC
it runs on. The first start (Start DiscRip.bat) puts it in DiscRip's folder; Help → Put DiscRip on the desktop
makes one there."""

from __future__ import annotations

import os
import struct
import subprocess
import sys
from pathlib import Path

from discrip.logsetup import log

NAME = "Start DiscRip.lnk"
STARTER = "Start DiscRip.bat"
ICON = "DiscRip.ico"

# The paths come in as environment variables, so no quote or accent in a folder's name can break the script.
_MAKE = """$ErrorActionPreference = 'Stop'
$dir = if ($env:DISCRIP_LNK_DIR) { $env:DISCRIP_LNK_DIR } else { [Environment]::GetFolderPath('Desktop') }
$s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $dir $env:DISCRIP_LNK_NAME))
if ($s.TargetPath -ne $env:DISCRIP_LNK_TARGET -or $s.IconLocation -ne "$env:DISCRIP_LNK_ICON,0") {
    $s.TargetPath = $env:DISCRIP_LNK_TARGET
    $s.WorkingDirectory = Split-Path $env:DISCRIP_LNK_TARGET
    $s.IconLocation = "$env:DISCRIP_LNK_ICON,0"
    $s.Description = 'Open DiscRip'
    $s.Save()
}"""


def ico_bytes(pngs: dict[int, bytes]) -> bytes:
    """An .ico file holding one PNG per size ({pixels: png}), so Windows never has to shrink a big one."""
    head, body = struct.pack("<HHH", 0, 1, len(pngs)), b""
    start = len(head) + 16 * len(pngs)
    for size, png in sorted(pngs.items()):
        side = 0 if size >= 256 else size               # 0 means 256
        head += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(png), start + len(body))
        body += png
    return head + body


def target(root: Path | None = None) -> Path | None:
    """What the shortcut starts: Start DiscRip.bat in the source folder, or the built program itself."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable)
    bat = (root or Path(__file__).resolve().parent.parent) / STARTER
    return bat if bat.is_file() else None


def icon_file(save) -> Path:
    """The picture the shortcut shows: the built program's own, else DiscRip.ico beside Start DiscRip.bat
    (`save(path)` writes it). Not in %APPDATA%: with Python from the Microsoft Store, Windows keeps what a
    program writes there in a private copy that the desktop can't see."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable)
    return save(Path(__file__).resolve().parent.parent / ICON)


def make(icon: Path, folder: Path | None = None, starts: Path | None = None) -> str:
    """Make (or put right) the shortcut in `folder`, None = the desktop. "" when it worked, else what
    went wrong. Never raises."""
    if sys.platform != "win32":
        return "shortcuts are only made on Windows"
    starts = starts or target()
    if starts is None:
        return f"{STARTER} isn't in DiscRip's folder"
    env = {**os.environ, "DISCRIP_LNK_DIR": str(folder or ""), "DISCRIP_LNK_NAME": NAME,
           "DISCRIP_LNK_TARGET": str(starts), "DISCRIP_LNK_ICON": str(icon)}
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _MAKE], env=env,
                           capture_output=True, text=True, errors="replace", timeout=60,
                           stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    return "" if r.returncode == 0 else (r.stderr or r.stdout or "").strip()[:300] or "PowerShell stopped"


def beside_program(icon: Path) -> None:
    """At every start: the shortcut in DiscRip's own folder, also after the folder was moved."""
    starts = target()
    if sys.platform != "win32" or starts is None or getattr(sys, "frozen", False):
        return                                          # the built program has the icon itself
    problem = make(icon, starts.parent, starts)
    if problem:
        log.info("The Start DiscRip shortcut couldn't be made: %s", problem)
