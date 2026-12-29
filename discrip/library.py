"""What is in your Movies and TV folders, for the window's Library tab.

A folder whose video files are named like episodes ("Show - S01E03 - Title.mkv", "S1.E3 ∙ Title.mkv")
is a show; any other folder with video files is a film ("Alien (1979) [tmdbid-348]"). A show's
missing episodes are the numbers between 1 and the highest one you have that no file holds.
Nothing here writes anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

VIDEO = {".mkv", ".mp4", ".m4v"}
# S01E03, S01E01-E02, S1.E3, S1.E1-E2 (IMDb style)
_EP_RE = re.compile(r"S(\d{1,2})\.?E(\d{1,3})(?:-E?(\d{1,3}))?", re.IGNORECASE)
_YEAR_RE = re.compile(r"^(.*?)\s*\((\d{4})\)\s*$")
_SKIP = {"extras", "featurettes", "behind the scenes", "specials", "trailers"}


@dataclass
class Item:
    kind: str                         # movie | tv
    name: str                         # "Alien", "Firefly"
    year: int | None
    folder: Path
    files: list[Path] = field(default_factory=list)
    episodes: dict = field(default_factory=dict)    # season -> sorted episode numbers you have
    small: list[Path] = field(default_factory=list)      # much smaller than the season's others (libcheck.py)
    twins: list = field(default_factory=list)            # other folders with the same film

    @property
    def title(self) -> str:
        return f"{self.name} ({self.year})" if self.year else self.name

    def missing(self) -> dict[int, list[int]]:
        """{season: [episode numbers below the highest one that no file holds]} (specials, S00, skipped)."""
        out = {}
        for season, have in self.episodes.items():
            if season == 0 or not have:
                continue
            gaps = [n for n in range(1, max(have) + 1) if n not in have]
            if gaps:
                out[season] = gaps
        return out

    def summary(self) -> str:
        """'S1 · 5 of 14' / 'Film' / 'Film · 2 files'."""
        if self.kind == "movie":
            return "Film" + (f" · {len(self.files)} files" if len(self.files) > 1 else "")
        parts = [f"S{s} · {len(e)} episode{'s' if len(e) != 1 else ''}"
                 for s, e in sorted(self.episodes.items()) if s]
        return ", ".join(parts) or f"{len(self.files)} files"

    def look_text(self) -> str:
        """'You have this film twice' / 'E05 is much smaller than the others' ("" when nothing is odd)."""
        if self.twins:
            return f"You have this film {'twice' if len(self.twins) == 1 else f'{len(self.twins) + 1} times'}"
        names = [f"S{n[0]} E{n[1][0]:02d}" for f in self.small if (n := episode_numbers(f.name))]
        if not names:
            return ""
        more = f" and {len(names) - 3} more" if len(names) > 3 else ""
        return f"{', '.join(names[:3])}{more} {'is' if len(names) == 1 else 'are'} much smaller than the others"

    def gaps_text(self) -> str:
        """'E04 missing' / 'S1: E04, E09 missing' ('' when nothing is missing)."""
        miss = self.missing()
        if not miss:
            return ""
        text = "; ".join((f"S{s}: " if len(miss) > 1 else "") + ", ".join(f"E{n:02d}" for n in nums[:6])
                         + ("…" if len(nums) > 6 else "") for s, nums in sorted(miss.items()))
        return text + " missing"


def episode_numbers(name: str) -> tuple[int, list[int]] | None:
    """'S1.E1-E2 ∙ Serenity.mkv' -> (1, [1, 2]); None when the name isn't an episode's."""
    m = _EP_RE.search(name)
    if not m:
        return None
    first = int(m.group(2))
    last = int(m.group(3)) if m.group(3) else first
    return int(m.group(1)), list(range(first, max(first, last) + 1))


def _videos(folder: Path, depth: int = 2) -> list[Path]:
    out = []
    try:
        for p in folder.iterdir():
            if p.is_dir():
                if depth > 1 and p.name.lower() not in _SKIP and not p.name.startswith("."):
                    out += _videos(p, depth - 1)
            elif p.suffix.lower() in VIDEO and ".incomplete" not in p.name and ".CHECK-ME" not in p.name:
                out.append(p)
    except OSError:
        pass
    return out


def _name_year(folder_name: str) -> tuple[str, int | None]:
    from discrip.naming import strip_id
    name = strip_id(folder_name).strip()
    m = _YEAR_RE.match(name)
    return (m.group(1), int(m.group(2))) if m else (name, None)


def scan(*roots: Path | None) -> list[Item]:
    """Every film and show in the folders (Movies and TV, which may be the same folder), by name."""
    seen, items = set(), []
    for root in roots:
        if root is None:
            continue
        root = Path(root)
        try:
            folders = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            continue
        for folder in folders:
            key = str(folder.resolve()).lower() if folder.exists() else str(folder).lower()
            if key in seen:
                continue
            seen.add(key)
            files = sorted(_videos(folder))
            if not files:
                continue
            name, year = _name_year(folder.name)
            eps: dict[int, set[int]] = {}
            for f in files:
                found = episode_numbers(f.name)
                if found:
                    eps.setdefault(found[0], set()).update(found[1])
            if eps:
                items.append(Item("tv", name, year, folder, files, {s: sorted(n) for s, n in eps.items()}))
            else:
                items.append(Item("movie", name, year, folder, files))
    from discrip import libcheck
    twins = libcheck.duplicates(items)
    for i in items:
        i.twins = twins.get(i.folder, [])
        i.small = libcheck.odd_sizes(i) if i.kind == "tv" else []
    return sorted(items, key=lambda i: i.name.lower())
