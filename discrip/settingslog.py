"""What you changed in the settings, and when: settings_log.json, newest last. Keys and passwords aren't kept."""

from __future__ import annotations

import json
import time
from pathlib import Path

from discrip.logsetup import log

FILE, MOST = "settings_log.json", 300
_SECRET = ("key", "password", "address", "username")


def read(state_dir: Path) -> list[dict]:
    try:
        data = json.loads((Path(state_dir) / FILE).read_text(encoding="utf-8"))
        return [d for d in data if isinstance(d, dict) and d.get("key")]
    except (OSError, ValueError, TypeError):
        return []


def note(state_dir: Path, changes: list[tuple[str, str, object, object, str]]) -> None:
    """Add (section, key, old, new, the setting's name in the window)."""
    if not changes:
        return
    when = time.strftime("%Y-%m-%d %H:%M")
    out = read(state_dir)
    for section, key, old, new, name in changes:
        secret = any(s in key for s in _SECRET)
        out.append({"when": when, "section": section, "key": key, "name": name,
                    "old": None if secret else old, "new": None if secret else new, "secret": secret})
    path = Path(state_dir) / FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(out[-MOST:], indent=0, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        log.debug("settings log not written: %s", exc)


def words(value) -> str:
    """A setting's value in plain words."""
    if value is True or value is False:
        return "on" if value else "off"
    if isinstance(value, list):
        return ", ".join(map(str, value)) or "nothing"
    return str(value) if value not in ("", None) else "blank"


def line(entry: dict) -> str:
    """'Track names in Danish: off → on'."""
    name = entry.get("name") or entry["key"]
    return f"{name}: changed" if entry.get("secret") else f"{name}: {words(entry.get('old'))} → {words(entry.get('new'))}"
