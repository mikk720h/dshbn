"""Whose turn it is to read whole files. Several programs that each read a file of 8 to 40 GB from one hard drive make
all of them many times slower: the drive's head runs back and forth between them.

What a rip or an encode waits for goes first (`first`); a check in the background lets it (`wait`)."""

from __future__ import annotations

import threading
from contextlib import contextmanager

_changed = threading.Condition()
_first = 0


@contextmanager
def first():
    """A rip or an encode waits for this."""
    global _first
    with _changed:
        _first += 1
    try:
        yield
    finally:
        with _changed:
            _first -= 1
            _changed.notify_all()


def wait(longest: float = 30 * 60) -> None:
    """A check in the background is about to read a whole file: when nothing goes first (or after `longest` s)."""
    with _changed:
        _changed.wait_for(lambda: _first == 0, longest)
