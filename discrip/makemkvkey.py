"""MakeMKV's free key ends after a month or two. DiscRip says so a few days before, instead of a disc failing.

MakeMKV's own page names the current free key and the month it is good until. Only the page is read; your key is
compared here on the PC and never sent anywhere. A bought key never ends, so then nothing is looked up."""

from __future__ import annotations

import calendar
import datetime
import hashlib
import json
import re
from pathlib import Path

from discrip import mkvsettings, notes
from discrip.logsetup import log

PAGE = "https://forum.makemkv.com/forum/viewtopic.php?f=5&t=1053"
FILE = "makemkv_key.json"
DAYS_BEFORE = 5
_KEY = re.compile(r"\bT-[A-Za-z0-9_@]{40,80}")
_ENDS = re.compile(r"valid (?:un)?till? (?:the )?(end of )?(?:(\d{1,2})\w{0,2} )?([A-Za-z]+)\.?(?: (\d{1,2})\w{0,2},?)? (\d{4})", re.I)
_MONTHS = {m[:3].lower(): i for i, m in enumerate(calendar.month_name) if m}


def read_page(html: str) -> tuple[str, datetime.date] | None:
    """(the free key, the last day it works) from MakeMKV's page."""
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html).replace("&nbsp;", " "))
    key, ends = _KEY.search(text), _ENDS.search(text)
    if not key or not ends:
        return None
    month, year = _MONTHS.get(ends[3][:3].lower()), int(ends[5])
    if not month:
        return None
    day = int(ends[2] or ends[4] or 0) or calendar.monthrange(year, month)[1]
    try:
        return key[0], datetime.date(year, month, day)
    except ValueError:
        return None


def my_key(cfg) -> str:
    try:
        return (mkvsettings.settings_backend(cfg.makemkv.settings_file).read(["app_Key"])["app_Key"] or "").strip()
    except (OSError, ValueError, KeyError):
        return ""


def _mark(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def _state(state_dir: Path) -> dict:
    try:
        data = json.loads((Path(state_dir) / FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _fetch(url: str) -> str:
    from discrip.updates import _fetch as get
    return get(url).decode("utf-8", "replace")


def look(cfg, fetch=_fetch, today: datetime.date | None = None) -> str:
    """What to tell you about the free key, "" when there is nothing. The page is read once a day at most, and only
    for a free key. A new key takes the note away."""
    today, state_dir = today or datetime.date.today(), Path(cfg.state_dir)
    key = my_key(cfg)
    mine = _mark(key) if key else ""
    for n in notes.load(state_dir):
        if n.get("makemkv_key") and n["makemkv_key"] != mine:
            notes.remove(state_dir, n["text"])                  # the key was changed since
    if not key.startswith("T-"):
        return ""
    known = _state(state_dir)
    ends = known.get("ends", {})
    if known.get("asked") != today.isoformat():
        try:
            found = read_page(fetch(PAGE))
        except Exception as exc:  # noqa: BLE001 - no internet: another day
            log.info("MakeMKV's free key couldn't be looked up: %s", exc)
            return ""
        if found:
            ends[_mark(found[0])] = found[1].isoformat()
        else:
            log.info("MakeMKV's page didn't say how long the free key lasts.")
        known = {"asked": today.isoformat(), "newest": _mark(found[0]) if found else known.get("newest", ""),
                 "ends": dict(list(ends.items())[-6:])}
        try:
            (state_dir / FILE).write_text(json.dumps(known), encoding="utf-8")
        except OSError:
            pass
    last = ends.get(mine)
    if not last:
        return ""
    left = (datetime.date.fromisoformat(last) - today).days
    if left > DAYS_BEFORE:
        return ""
    when = f"ends on {last}" if left > 0 else "ends today" if left == 0 else f"ended on {last}"
    new = " The new one is on MakeMKV's page now." if known.get("newest") not in ("", mine) else \
        " The new one comes on MakeMKV's page around then."
    text = f"MakeMKV's free key {when}, and then it reads no more discs.{new} Paste it in MakeMKV: Help, Register. {PAGE}"
    for n in notes.load(state_dir):
        if n.get("makemkv_key") and n["text"] != text:
            notes.remove(state_dir, n["text"])
    return text if notes.add(state_dir, text, makemkv_key=mine) else ""
