"""Glue between the (thread-based, callback-driven) core and Qt.

Core code runs in plain Python threads. It reports through Bridge signals, which Qt delivers
to the GUI thread. When the core needs an answer (title picker, episode review, ...), GuiUI
emits a Request and blocks its own thread until the GUI thread has shown the dialog.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, Signal

from discrip.makemkv import MakeMKVError
from discrip.pipeline import UI


class Bridge(QObject):
    log_line = Signal(str, int)                       # message, level
    rip_label = Signal(str)
    rip_progress = Signal(float, str)
    rip_eta = Signal(object)                          # seconds left (drive pauses counted) or None
    rip_sizes = Signal(object)                        # (bytes of this title, bytes of the ones after it)
    encode_progress = Signal(str, str, float, str, object)   # job id, label, fraction, status, eta
    queue_changed = Signal()
    request = Signal(object)                          # Request
    drives = Signal(object)                           # list[Drive] or Exception
    scanned = Signal(str, object)                     # a new disc's name, DiscScan or Exception
    rip_finished = Signal(object, object)             # RipResult | None, Exception | None
    disc_ripped = Signal(object)                      # RipResult
    identified = Signal(str, object, str, str)        # name, year, "movie"/"tv", note ("disc 2 of 6")
    details = Signal(object)                          # {"format", "found", "language"} of the disc
    notify = Signal(str, str)                         # title, text


@dataclass
class Request:
    kind: str                     # titles | confirm | text | review | tracks
    args: tuple
    result: object = None
    done: threading.Event = field(default_factory=threading.Event)
    early: bool = False           # asked before anything of the disc was ripped
    cancelled: bool = False       # Cancel while Start a series is on: the disc isn't ripped (if asked early)


class GuiUI(UI):
    """pipeline.UI for the GUI. interactive=False never asks, like the CLI's watch."""

    def __init__(self, bridge: Bridge, stop: threading.Event, interactive: bool = True):
        self.bridge, self.stop, self.interactive = bridge, stop, interactive
        self.ripping = False                          # a title of the disc has been started

    def cancelled(self) -> bool:
        return self.stop.is_set()

    def _ask(self, kind: str, *args):
        if not self.interactive or self.stop.is_set():
            return None
        req = Request(kind, args, early=not self.ripping)
        self.bridge.request.emit(req)
        while not req.done.wait(0.2):
            if self.stop.is_set():
                return None
        if req.cancelled and req.early:
            raise MakeMKVError("Cancelled")
        return req.result

    def ask_titles(self, candidates, why):
        return self._ask("titles", candidates, why)

    def confirm(self, question, default=True):
        return self._ask("confirm", question, default)

    def ask_text(self, question, default=""):
        return self._ask("text", question, default)

    def ask_film(self, label, duration, why, guesses):
        if not self.interactive or self.stop.is_set():
            return None
        found = guesses()
        return self._ask("film", label, duration, why, found, self.find_films) if found else None

    find_films = None                                 # the window's film search, for "None of these"

    def ask_editions(self, display, titles, suggested):
        return self._ask("editions", display, titles, suggested)

    def ask_languages(self, question, offered, suggested):
        return self._ask("languages", question, offered, suggested)

    def ask_series(self, show, season, first, why=""):
        """(show, season, first episode) in one window, or None."""
        return self._ask("series", show, season, first, why)

    later = None                                      # what to do with something that must not stop the rip

    def review_episodes(self, plans, show, naming, first_episode, session):
        return self._ask("review", plans, show, naming, first_episode, session)

    def ask_other_disc(self, what, show, unnamed):
        return self._ask("otherdisc", what, show, unnamed)

    def ask_tracks(self, title, groups):
        return self._ask("tracks", title, groups)

    def ask_subtitle_language(self, lang, path, candidates):
        if self.ripping and self.later is not None:   # never in the middle of a rip: a note for afterwards
            self.later(lang, candidates)
            return None
        return self._ask("sublang", lang, path, candidates)

    def disc_identified(self, name, year, kind, note=""):
        self.bridge.identified.emit(name, year, kind, note)

    def disc_details(self, details):
        self.bridge.details.emit(dict(details))

    def rip_sizes(self, now, after):
        self.bridge.rip_sizes.emit((now, after))

    def rip_started(self, label, index, total):
        self.ripping = True
        self.bridge.rip_label.emit(f"Ripping {label}" + (f"  ({index}/{total})" if total > 1 else ""))
        self.bridge.rip_eta.emit(None)
        self.bridge.rip_progress.emit(0.0, "")

    def rip_eta(self, seconds):
        self.bridge.rip_eta.emit(seconds)

    def rip_progress(self, fraction, status):
        self.bridge.rip_progress.emit(fraction, status)

    def rip_step(self, status):
        self.bridge.rip_progress.emit(-1.0, status)      # < 0: a step without progress (see on_rip_progress)


class QtLogHandler(logging.Handler):
    def __init__(self, bridge: Bridge):
        super().__init__(logging.INFO)
        self.bridge = bridge
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record):
        try:
            self.bridge.log_line.emit(self.format(record), record.levelno)
        except RuntimeError:   # bridge already deleted while shutting down
            pass
