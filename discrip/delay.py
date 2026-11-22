"""Start later: "at 23:00" (the next 23:00) or "in 3" (hours, 1-24)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

MAX_HOURS = 24


class DelayError(ValueError):
    pass


def at_time(text: str, now: datetime | None = None) -> datetime:
    """'23:00' or '7:30' -> the next moment with that clock time (tomorrow if it has passed today)."""
    m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})\s*", text or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise DelayError(f"not a time of day: {text!r} (use e.g. 23:00)")
    now = now or datetime.now()
    target = now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    return target if target > now else target + timedelta(days=1)


def wait_hours(text: str) -> int:
    """'3' -> 3 (hours). Whole hours from 1 to 24."""
    s = (text or "").strip()
    if not s.isdigit() or not 1 <= int(s) <= MAX_HOURS:
        raise DelayError(f"not a wait: {text!r} (use a whole number of hours, 1-{MAX_HOURS})")
    return int(s)


def left_text(target: datetime, now: datetime | None = None) -> str:
    """Time left as h:mm:ss."""
    left = max(0, int((target - (now or datetime.now())).total_seconds()))
    return f"{left // 3600}:{left % 3600 // 60:02d}:{left % 60:02d}"
