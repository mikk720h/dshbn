"""What was cut out of your own notepad (Notes…, notes_cut.json) and out of DiscRip's notes (discrip_notes_cut.json),
so a cut can always be put back, also after DiscRip was closed or something else was copied."""

from __future__ import annotations

import json
import time
from pathlib import Path

FILE = "notes_cut.json"
DISCRIP_FILE = "discrip_notes_cut.json"
KEEP = 100                          # so many cuts are kept


def load(folder: Path, file: str = FILE) -> list[dict]:
    """[{"when", "text"}], the newest last. OSError or ValueError when the file is there but can't be read, so
    nobody writes a shorter list over it."""
    try:
        found = json.loads((Path(folder) / file).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    if not isinstance(found, list):
        raise ValueError(f"{file} isn't a list")
    return [c for c in found if isinstance(c, dict) and isinstance(c.get("text"), str)]


def _save(folder: Path, cuts: list[dict], file: str) -> None:
    path = Path(folder) / file
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cuts[-KEEP:], indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def add(folder: Path, text: str, file: str = FILE, **about) -> None:
    _save(folder, [*load(folder, file), {"when": time.strftime("%Y-%m-%d %H:%M"), "text": text, **about}], file)


def drop_last(folder: Path, file: str = FILE) -> None:
    """The newest cut is back in the notes."""
    _save(folder, load(folder, file)[:-1], file)


def last(folder: Path, file: str = FILE) -> dict | None:
    try:
        return (load(folder, file) or [None])[-1]
    except (OSError, ValueError):
        return None
