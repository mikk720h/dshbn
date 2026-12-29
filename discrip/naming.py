"""Turning disc labels into names, and names into safe, Plex/Jellyfin-friendly paths."""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

WIN_MAX_PATH = 260

# Trailing label noise: disc numbers, formats, regions, editions-in-label
_NOISE = re.compile(
    r"[\s_.,-]+(?:DISC|DISK|D)[\s_.-]?\d+$"
    r"|[\s_.,-]+(?:BLU[\s_.-]?RAY|BLURAY|BD|BD25|BD50|BD66|BD100|DVD|DVD5|DVD9|UHD|4K|HD|3D|2D"
    r"|WW|EU|EUR|EURO|EUROPE|UK|US|USA|DK|NORDIC|SCANDINAVIAN|SCAN|SCN|NTSC|PAL|WS|FS|R1|R2|R4|RA|RB|RC|SE"
    r"|GBR|DES|DEU|GER|FRA|ESP|ITA|NLD|SWE|NOR|DAN|ENG|JPN|AUS"
    r"|G5\d)$",                     # Universal's code for the countries a disc is for: 'THE_WORLDS_END_G55'
    re.IGNORECASE,
)
_CODE_WORD = re.compile(r"(?=.*\d)(?=.*[^\W\d_])[^\W_]{2,}")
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


def without_code(name: str) -> str:
    """The name without a last word of letters and digits, which is often the maker's code and not part of the title
    ('The Worlds End X7' -> 'The Worlds End'); '' when there is none. Only a lookup can say if that is right."""
    words = name.split()
    return " ".join(words[:-1]) if len(words) > 1 and _CODE_WORD.fullmatch(words[-1]) else ""


def label_initials(label: str) -> str:
    """A label made of initials ('JD_MTM_EURO': Jeff Dunham: Minding the Monsters) -> 'JDMTM';
    '' when the label reads as words ('THE_MATRIX', 'ALIEN'). Short words of letters only, at least
    four letters together."""
    words = clean_label(label).split()
    if not words or not all(w.isalpha() and len(w) <= 4 for w in words):
        return ""
    letters = "".join(words).upper()
    return letters if 4 <= len(letters) <= 12 else ""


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


# --------------------------------------------------------------------------- movie naming

def edition_label(item_title: str, media_title: str, year: int | str | None) -> str:
    """'Alien 1979 Theatrical Release' -> 'Theatrical Release', "Alien Director's Cut" -> "Director's Cut"."""
    s = (item_title or "").strip()
    if media_title and s.lower().startswith(media_title.lower()):
        s = s[len(media_title):]
    s = s.strip(" -:")
    if year and s.startswith(str(year)):
        s = s[len(str(year)):]
    s = s.strip(" -:()")
    return s


def movie_name(template: str, *, override: str = "", year_override: int | None = None,
               db_name: str = "", db_year: int | None = None, label: str = "") -> tuple[str, str, int | None]:
    """Return (display name, title, year). Priority: --name > TheDiscDB / known disc > disc label."""
    if override:
        # The disc's year belongs to the disc's title, not to a name the user typed.
        title, year = override.strip(), year_override
        m = re.match(r"^(.*?)\s*\((\d{4})\)$", title)
        if m and not year_override:          # --name "Alien (1979)"
            title, year = m.group(1), int(m.group(2))
    else:
        title = db_name or clean_label(label) or "Unknown Disc"
        year = year_override or db_year
    return format_name(template, title, year), title, year


ID_STYLES = ("jellyfin", "plex", "none")
_ID_TAG = re.compile(r"(?:\s*(?:\[(?:tmdbid|imdbid)[-=][^\]]+\]|\{(?:tmdb|imdb)-[^}]+\}))+\s*$", re.IGNORECASE)


def id_tag(style: str, tmdb_id: int | None, imdb_id: str | None = None) -> str:
    """The film's IMDb and TMDB ids the way Jellyfin (' [imdbid-tt0078748] [tmdbid-348]') or Plex
    (' {imdb-tt0078748} {tmdb-348}') reads them in a folder name; either may be missing."""
    if style == "none":
        return ""
    tags = []
    if imdb_id:
        tags.append(f"{{imdb-{imdb_id}}}" if style == "plex" else f"[imdbid-{imdb_id}]")
    if tmdb_id:
        tags.append(f"{{tmdb-{tmdb_id}}}" if style == "plex" else f"[tmdbid-{tmdb_id}]")
    return "".join(f" {t}" for t in tags)


def strip_id(folder_name: str) -> str:
    """'Alien (1979) [imdbid-tt0078748] [tmdbid-348]' -> 'Alien (1979)'."""
    return _ID_TAG.sub("", folder_name)


def plan_movie_outputs(output_dir: Path, name: str, ext: str, titles: list, editions: dict[int, str],
                       tag: str = "") -> list[tuple[object, Path]]:
    """[(title, destination)] — one movie folder ('Alien (1979)', plus `tag`, e.g. ' [tmdbid-348]').

    One title: 'Alien (1979) [tmdbid-348]/Alien (1979).mkv'. Several titles (cuts of one film): every
    file starts with the whole folder name, ids included, the way Jellyfin groups versions of one film:
    'Alien (1979) [tmdbid-348] - Director's Cut.mkv'. A title whose edition is "" is the standard
    version and is named exactly like the folder (only the first one; another gets 'title N')."""
    folder = Path(output_dir) / (safe_name(name) + tag)
    if len(titles) == 1:
        return [(titles[0], folder / f"{safe_name(name)}.{ext}")]
    base = folder.name
    out = []
    used: set[str] = set()
    for t in titles:
        suffix = (editions.get(t.id) or "").strip()
        if suffix and safe_name(suffix).lower() == base.lower():
            suffix = ""
        if not suffix and base in used:
            suffix = f"title {t.id}"
        fname = safe_name(f"{base} - {suffix}") if suffix else base
        while fname in used:
            fname = safe_name(f"{fname} - {t.id}")
        used.add(fname)
        out.append((t, folder / f"{fname}.{ext}"))
    return out


def long_path(path: Path) -> Path:
    r"""Windows: a path of 260+ characters needs the \\?\ prefix (warns when used). Elsewhere: unchanged."""
    if os.name != "nt":
        return Path(path)
    s = str(Path(path).absolute())
    if len(s) < WIN_MAX_PATH or s.startswith("\\\\?\\"):
        return Path(path)
    from discrip.logsetup import log
    log.warning("Path is %d characters (Windows limit %d); using a \\\\?\\ path: %s", len(s), WIN_MAX_PATH, s)
    return Path("\\\\?\\UNC\\" + s[2:] if s.startswith("\\\\") else "\\\\?\\" + s)
