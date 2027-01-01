"""What was cut out of your own notepad (Notes…), kept in notes_cut.json so a cut can always be put back, also
after DiscRip was closed or something else was copied."""

from __future__ import annotations

import json
import time
from pathlib import Path

FILE = "notes_cut.json"
KEEP = 100                          # so many cuts are kept


def load(folder: Path) -> list[dict]:
    """[{"when", "text"}], the newest last. OSError or ValueError when the file is there but can't be read, so
    nobody writes a shorter list over it."""
    try:
        found = json.loads((Path(folder) / FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    if not isinstance(found, list):
        raise ValueError(f"{FILE} isn't a list")
    return [c for c in found if isinstance(c, dict) and isinstance(c.get("text"), str)]


def _save(folder: Path, cuts: list[dict]) -> None:
    path = Path(folder) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cuts[-KEEP:], indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def add(folder: Path, text: str) -> None:
    _save(folder, [*load(folder), {"when": time.strftime("%Y-%m-%d %H:%M"), "text": text}])


def drop_last(folder: Path) -> None:
    """The newest cut is back in the notes."""
    _save(folder, load(folder)[:-1])


def last(folder: Path) -> dict | None:
    try:
        return (load(folder) or [None])[-1]
    except (OSError, ValueError):
        return None
