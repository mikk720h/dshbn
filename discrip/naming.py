"""Turning disc labels into names, and names into safe, Plex/Jellyfin-friendly paths."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

# Trailing label noise: disc numbers, formats, regions, editions-in-label
_NOISE = re.compile(
    r"[\s_.-]+(?:DISC|DISK|D)[\s_.-]?\d+$"
    r"|[\s_.-]+(?:BLU[\s_.-]?RAY|BLURAY|BD|BD25|BD50|BD66|BD100|DVD|DVD5|DVD9|UHD|4K|HD|3D|2D"
    r"|WW|EU|UK|US|USA|DK|NORDIC|SCANDINAVIAN|SCAN|NTSC|PAL|WS|FS|R1|R2|R4|RA|RB|RC|SE)$",
    re.IGNORECASE,
)
_SMALL_WORDS = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "nor", "of", "on", "or",
                "the", "to", "vs", "via", "with", "from"}
_ROMAN = re.compile(r"^(?=[ivxlcdm]+$)m{0,3}(cm|cd|d?c{0,3})(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})$", re.IGNORECASE)
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def clean_label(label: str) -> str:
    """'THE_MATRIX' -> 'The Matrix', 'ALIEN_WW' -> 'Alien', 'LOTR_FOTR_DISC1' -> 'Lotr Fotr'."""
    s = (label or "").strip()
    if not s:
        return ""
    prev = None
    while prev != s:
        prev = s
        s = _NOISE.sub("", s).strip(" _.-")
    s = re.sub(r"[_.]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s.isupper() or s.islower():
        s = title_case(s)
    return s


def title_case(s: str) -> str:
    words = s.lower().split(" ")
    out = []
    for i, w in enumerate(words):
        if _ROMAN.match(w) and len(w) > 1 and w not in ("mix", "did", "mid", "dim", "civil", "vivid", "liv"):
            out.append(w.upper())
        elif 0 < i < len(words) - 1 and w in _SMALL_WORDS:
            out.append(w)
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out)


def safe_name(name: str) -> str:
    """Make a file/folder name legal on Windows *and* Linux (same library on both).

    ':' -> ' -' ("Mission: Impossible" -> "Mission - Impossible"), '/' and '\\' -> '-',
    other illegal characters removed, no trailing dots/spaces, no reserved device names.
    """
    s = unicodedata.normalize("NFC", name or "")
    s = re.sub(r"\s*:\s*", " - ", s)
    s = re.sub(r"\s*[/\\]\s*", "-", s)
    s = s.replace('"', "'")
    s = re.sub(r'[<>|?*\x00-\x1f]', "", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = s.rstrip(". ")
    if not s:
        s = "Untitled"
    if s.split(".")[0].upper() in _WIN_RESERVED:
        s = "_" + s
    return s


def format_name(template: str, title: str, year: int | str | None = None) -> str:
    """Apply [behavior] naming; '{title} ({year})' becomes just the title if the year is unknown."""
    y = str(year) if year else ""
    s = template.format(title=title, year=y)
    if not y:
        s = re.sub(r"\s*[(\[]\s*[)\]]", "", s)
    return re.sub(r"\s+", " ", s).strip(" -")


def movie_path(output_dir: Path, name: str, ext: str) -> Path:
    """output_dir/Name (Year)/Name (Year).ext"""
    n = safe_name(name)
    return Path(output_dir) / n / f"{n}.{ext}"


def unique_path(path: Path) -> Path:
    """'X.mkv' -> 'X - 2.mkv' if X.mkv already exists (never overwrite a finished file)."""
    if not path.exists():
        return path
    for i in range(2, 1000):
        cand = path.with_name(f"{path.stem} - {i}{path.suffix}")
        if not cand.exists():
            return cand
    raise FileExistsError(path)
