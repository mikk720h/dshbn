"""DiscRip's notes: what DiscRip has to tell you that you do yourself later ("Remember to delete the DVD version of
Alien (1979)"). Not your own notepad (Notes…, notes.txt). They stay until you tick them, or until DiscRip sees that
it is done."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from discrip.logsetup import log

FILE = "discrip_notes.json"
_lock = threading.RLock()


def load(state_dir: Path) -> list[dict]:
    """[{"when", "text", ...}], the oldest first."""
    try:
        data = json.loads((Path(state_dir) / FILE).read_text(encoding="utf-8"))
        return [n for n in data if isinstance(n, dict) and n.get("text")] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(state_dir: Path, notes: list[dict]) -> bool:
    path = Path(state_dir) / FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(notes, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError as exc:
        log.warning("DiscRip's notes couldn't be saved: %s", exc)
        return False


def add(state_dir: Path, text: str, **about) -> bool:
    """A new note, unless the same one is there already."""
    with _lock:
        notes = load(state_dir)
        if any(n["text"] == text for n in notes):
            return False
        ok = _save(state_dir, [*notes, {"when": time.strftime("%Y-%m-%d %H:%M"), "text": text, **about}])
    log.info("DiscRip's notes: %s", text)
    return ok


def remove(state_dir: Path, *texts: str) -> bool:
    """False when they couldn't be taken out."""
    with _lock:
        notes = load(state_dir)
        left = [n for n in notes if n["text"] not in texts]
        return len(left) == len(notes) or _save(state_dir, left)


def put_back(state_dir: Path, cut: list[dict]) -> bool:
    """Notes that were cut are there again, before the newer ones."""
    with _lock:
        notes = load(state_dir)
        there = {n["text"] for n in notes}
        return _save(state_dir, [*(n for n in cut if n["text"] not in there), *notes])
