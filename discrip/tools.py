"""Finding the external programs (makemkvcon, HandBrakeCLI, mkvmerge, ffprobe)."""

from __future__ import annotations

import os
import platform
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path

from discrip.config import Config, program_dir


class ToolNotFound(Exception):
    pass


@dataclass(frozen=True)
class Tool:
    name: str
    argv: tuple[str, ...]  # command prefix, e.g. ("makemkvcon",) or ("flatpak", "run", ...)

    def cmd(self, *args: str | os.PathLike) -> list[str]:
        return [*self.argv, *(str(a) for a in args)]

    def __str__(self) -> str:
        return " ".join(self.argv)


IS_WINDOWS = platform.system() == "Windows"


def _win_dirs(*parts: str) -> list[Path]:
    roots = [os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
             os.environ.get("ProgramFiles", r"C:\Program Files"),
             os.environ.get("ProgramW6432", r"C:\Program Files")]
    out: list[Path] = []
    for r in roots:
        p = Path(r, *parts)
        if p not in out:
            out.append(p)
    return out


# name -> (PATH names, extra Windows locations, extra Linux locations, install hint)
_SPECS: dict[str, tuple[list[str], list[Path], list[Path], str]] = {
    "makemkvcon": (
        ["makemkvcon64", "makemkvcon"] if IS_WINDOWS else ["makemkvcon"],
        [d / "makemkvcon64.exe" for d in _win_dirs("MakeMKV")] + [d / "makemkvcon.exe" for d in _win_dirs("MakeMKV")],
        [Path("/usr/bin/makemkvcon"), Path("/usr/local/bin/makemkvcon"), Path("/opt/makemkv/bin/makemkvcon")],
        "Install MakeMKV from https://www.makemkv.com/ (Linux: the makemkv-bin/makemkv-oss packages).",
    ),
    "handbrake": (
        ["HandBrakeCLI"],
        [d / "HandBrakeCLI.exe" for d in _win_dirs("HandBrake")] + [d / "HandBrakeCLI.exe" for d in _win_dirs("HandBrakeCLI")],
        [Path("/usr/bin/HandBrakeCLI"), Path("/usr/local/bin/HandBrakeCLI")],
        "Install HandBrakeCLI (Windows: the separate 'Command Line Version' download from handbrake.fr, "
        "placed next to discrip or in C:\\Program Files\\HandBrake; Linux: the handbrake-cli package or "
        "the Flatpak 'fr.handbrake.ghb').",
    ),
    "mkvmerge": (
        ["mkvmerge"],
        [d / "mkvmerge.exe" for d in _win_dirs("MKVToolNix")],
        [Path("/usr/bin/mkvmerge")],
        "Optional: install MKVToolNix for post-rip track verification.",
    ),
    "ffprobe": (
        ["ffprobe"],
        [],
        [Path("/usr/bin/ffprobe")],
        "Optional: install FFmpeg for post-rip track verification.",
    ),
    "subtitleedit": (
        ["SubtitleEdit"],
        [d / "SubtitleEdit.exe" for d in _win_dirs("Subtitle Edit")],
        [],
        "Optional: install Subtitle Edit (nikse.dk) so DiscRip can read each subtitle track and check its "
        "language.",
    ),
}

_FLATPAK_HANDBRAKE = ("flatpak", "run", "--command=HandBrakeCLI", "fr.handbrake.ghb")


def _flatpak_handbrake_installed() -> bool:
    if IS_WINDOWS or not shutil.which("flatpak"):
        return False
    for base in (Path("/var/lib/flatpak/app"), Path.home() / ".local/share/flatpak/app"):
        if (base / "fr.handbrake.ghb").is_dir():
            return True
    return False


def _winget_paths(exe: str) -> list[Path]:
    """Where winget puts a "portable" program (HandBrakeCLI is one), found even before DiscRip restarts
    and picks up the new PATH."""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return []
    base = Path(local, "Microsoft", "WinGet")
    return [base / "Links" / f"{exe}.exe", *sorted((base / "Packages").glob(f"*/{exe}.exe"))]


def split_command(text: str) -> list[str]:
    """Split a command line from config.toml. Quotes group words on both OSes; on Windows
    backslashes are path separators, not escapes ('"C:\\Program Files\\x.exe" --flag')."""
    if not IS_WINDOWS:
        return shlex.split(text)
    lexer = shlex.shlex(text, posix=True)
    lexer.whitespace_split = True
    lexer.escape = ""
    return list(lexer)


def find_tool(name: str, override: str = "") -> Tool:
    """Locate a tool. `override` (from config) wins; raises ToolNotFound with an install hint."""
    path_names, win_paths, linux_paths, hint = _SPECS[name]
    pretty = "HandBrakeCLI" if name == "handbrake" else name

    if override.strip():
        # Allow either a path or a full command line (e.g. a flatpak invocation).
        p = Path(os.path.expandvars(override)).expanduser()
        if p.is_file():
            return Tool(name, (str(p),))
        found = shutil.which(override)
        if found:
            return Tool(name, (found,))
        parts = split_command(override)
        if len(parts) > 1 and (Path(parts[0]).is_file() or shutil.which(parts[0])):
            return Tool(name, tuple(parts))
        raise ToolNotFound(f"{pretty}: configured path '{override}' does not exist.")

    local = program_dir() / (f"{path_names[0]}.exe" if IS_WINDOWS else path_names[0])
    if local.is_file():
        return Tool(name, (str(local),))
    for n in path_names:
        found = shutil.which(n)
        if found:
            return Tool(name, (found,))
    for p in (win_paths + _winget_paths(path_names[0]) if IS_WINDOWS else linux_paths):
        if p.is_file():
            return Tool(name, (str(p),))
    if name == "handbrake" and _flatpak_handbrake_installed():
        return Tool(name, _FLATPAK_HANDBRAKE)
    raise ToolNotFound(f"{pretty} not found. {hint} Or set its path in config.toml [paths].")


def find_optional(name: str, override: str = "") -> Tool | None:
    try:
        return find_tool(name, override)
    except ToolNotFound:
        return None


@dataclass
class Toolset:
    makemkvcon: Tool | None
    handbrake: Tool | None
    mkvmerge: Tool | None
    ffprobe: Tool | None
    subtitleedit: Tool | None = None

    def require(self, *names: str) -> None:
        missing = [n for n in names if getattr(self, n) is None]
        if missing:
            msgs = []
            for n in missing:
                try:
                    find_tool(n)
                except ToolNotFound as exc:
                    msgs.append(str(exc))
            raise ToolNotFound("\n".join(msgs) or f"missing tools: {', '.join(missing)}")


def detect_tools(cfg: Config) -> Toolset:
    """Find every tool; missing ones are None (call .require() where they're needed)."""
    def get(name, override):
        try:
            return find_tool(name, override)
        except ToolNotFound:
            if override:
                raise  # a wrong explicit path should always be reported
            return None

    return Toolset(
        makemkvcon=get("makemkvcon", cfg.paths.makemkvcon),
        handbrake=get("handbrake", cfg.paths.handbrake),
        mkvmerge=get("mkvmerge", cfg.paths.mkvmerge),
        ffprobe=get("ffprobe", cfg.paths.ffprobe),
        subtitleedit=get("subtitleedit", cfg.paths.subtitleedit),
    )
