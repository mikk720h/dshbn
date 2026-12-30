"""A newer DiscRip installs itself when nothing is going on: DiscRip closes, updates and opens again as it was.

The folder on this PC goes first: when it was updated while DiscRip is open, DiscRip only has to open again. GitHub is
asked once a day.

It never does that in the middle of something: not during a rip, an encode, a check, a scan or a question, not with a
scanned disc that waits for Rip disc, and not while you use DiscRip or just did."""

from __future__ import annotations

import json
import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog

from discrip import selfupdate
from discrip.logsetup import log

QUIET = 120                    # seconds without anything going on before it updates
LOOK = 60                      # DiscRip's folder on this PC is looked at this often while nothing goes on (no internet)
GITHUB = 24 * 3600             # GitHub is asked for a newer DiscRip this often
AGAIN = 24 * 3600              # an update that didn't work is tried again by itself after a day
# work in the background that must not be cut off (by the threads' names)
WORKING = {"episode-check", "danish-subtitles", "background", "pcsetup", "wrong-show", "show-complete", "xxx-warning",
           "read-test", "server-films"}


class AutoUpdate:
    """Mixed into MainWindow."""

    AS_BEFORE = "open-as-before.json"          # how the window was, for the DiscRip that opens after the update
    ASKED = "github-asked.json"                # when GitHub last said there is nothing newer
    TRIED = "auto_update.json"                 # the last update that was tried by itself

    def _start_auto_update(self):
        self._auto_updating = False            # DiscRip closes now because of an update nobody asked for
        self._auto_declined = ""               # the version you said "Don't update" to
        self._quiet_since = self._looked_at = time.monotonic()
        self._local_new = ""                   # the newer commit DiscRip's folder on this PC is on
        self._local_broken = ""                # ... one that can't open
        self._looking_here = False
        self.auto_timer = QTimer(self)
        self.auto_timer.timeout.connect(self._auto_tick)
        self.auto_timer.start(5000)

    def _auto_wanted(self) -> bool:
        new = self._self_update
        return new is not None and self.cfg.behavior.auto_update and not (new.latest and new.latest == self._auto_declined)

    def _something_going_on(self) -> str:
        """What an update has to wait for; "" when nothing goes on."""
        from discrip import power, ripmark
        if self._work_left() or getattr(self, "_finishing_rip", False) \
                or getattr(self, "_installing_new", False):
            return "a rip or an encode"
        if self.scanning() or (self._disc or {}).get("ready"):
            return "the disc that was put in"
        if self.rip_at is not None or self.shutdown_box.isChecked():
            return "what was planned"
        if self._rip_suspect:
            return "a rip that needs a look"
        if self._update_waits():
            return "the moment you chose"
        if any(t.name in WORKING for t in threading.enumerate()):
            return "work in the background"
        notes = (self._notes, self._discrip_notes)               # these keep what is in them by themselves
        if QApplication.activeModalWidget() is not None or QApplication.activePopupWidget() is not None or any(
                isinstance(w, QDialog) and w.isVisible() and w not in notes for w in QApplication.topLevelWidgets()):
            return "an open window"
        if QApplication.activeWindow() is not None and (power.idle_seconds() or 0) < QUIET:
            return "you"
        if ripmark.others(self.cfg.state_dir):
            return "another DiscRip"
        return ""

    def _auto_tick(self):
        if self._quitting:
            return
        now = time.monotonic()
        if not self.cfg.behavior.auto_update or self._something_going_on():
            self._quiet_since = now
            return
        self._look_here(now)
        if self._local_new:                    # what is on this PC goes first; nothing needs to be fetched
            if now - self._quiet_since >= QUIET:
                log.info("Nothing is going on: DiscRip opens again as the newer one in its folder on this PC.")
                self._auto_updating = self.restart_after = self._quitting = True
                self._keep_as_before()
                QTimer.singleShot(0, self.close)
            return
        if not self._auto_wanted() or now - self._quiet_since < QUIET or getattr(self, "_looking_for_update", False) \
                or not self._first_try():
            return
        log.info("%s Nothing is going on, so it is installed now and DiscRip opens again.", self._self_update.text())
        self._auto_updating = self._update_on_quit = self._quitting = True
        self._keep_as_before()
        QTimer.singleShot(0, self.close)

    # -- the folder on this PC
    def _look_here(self, now: float):
        """Was DiscRip's folder on this PC updated while this DiscRip is open? Looked at in the background."""
        if self._local_new or self._looking_here or not self._started_on or now - self._looked_at < LOOK \
                or selfupdate.source_dir() is None:
            return
        self._looked_at, self._looking_here = now, True
        started, broken, found = self._started_on, self._local_broken, []

        def work():
            commit = selfupdate.folder_newer(started)
            if commit and commit != broken:
                found.append((commit, selfupdate.opens()))
        t = threading.Thread(target=work, name="folder-look", daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(200, poll)
                return
            self._looking_here = False
            if not found:
                return
            commit, problem = found[0]
            if problem:                        # half-finished work: this DiscRip stays open
                self._local_broken = commit
                log.warning("DiscRip's folder on this PC is newer, but that one can't open (%s). This one stays open.", problem)
                return
            self._local_new = commit
            log.info("DiscRip's folder on this PC is newer: DiscRip opens again when nothing is going on.")
            self._show_version()
        QTimer.singleShot(200, poll)

    # -- GitHub
    def _look_at_github(self):
        """At the start and every 3 hours: GitHub is asked when the last answer "nothing newer" is a day old."""
        try:
            at = json.loads((self.cfg.state_dir / self.ASKED).read_text(encoding="utf-8"))["at"]
            if 0 <= time.time() - at < GITHUB:
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self.look_for_update()

    def _github_answered(self, newer: bool):
        """A newer one that isn't in yet is asked for again at the next start, so it isn't forgotten."""
        file = self.cfg.state_dir / self.ASKED
        try:
            if newer:
                file.unlink(missing_ok=True)
            else:
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(json.dumps({"at": time.time()}), encoding="utf-8")
        except OSError as exc:
            log.debug("When GitHub was asked isn't kept: %s", exc)

    def _first_try(self) -> bool:
        """False when this same update was tried less than a day ago and didn't work: without this DiscRip would close and
        open again and again."""
        new, file = self._self_update, self.cfg.state_dir / self.TRIED
        this = f"{self._started_on} {new.latest} {new.commits}"
        try:
            last = json.loads(file.read_text(encoding="utf-8"))
            if last["update"] == this and 0 <= time.time() - last["at"] < AGAIN:
                return False
        except (OSError, ValueError, KeyError, TypeError):
            pass
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(json.dumps({"update": this, "at": time.time()}), encoding="utf-8")
        except OSError as exc:                 # it couldn't be remembered, so it could go on forever
            log.debug("DiscRip doesn't update itself: %s", exc)
            return False
        return True

    def _note_not_updated(self, why: str):
        from discrip import notes
        notes.add(self.cfg.state_dir, f"DiscRip couldn't update itself: {why}. It goes on as it was.")

    # -- the window opens as it was
    def _keep_as_before(self):
        how = ("small" if self._small is not None and self._small.isVisible() else
               "hidden" if self.tray and not self.isVisible() else
               "minimized" if self.isMinimized() else "shown")
        try:
            (self.cfg.state_dir / self.AS_BEFORE).write_text(json.dumps({"how": how, "away": self._away_since}),
                                                             encoding="utf-8")
        except OSError as exc:
            log.debug("The window opens the normal way after the update: %s", exc)

    def _open_as_before(self) -> bool:
        """After an update nobody asked for: the window opens as it was and doesn't take the keyboard from what you do.
        False: there was none, so it opens the normal way."""
        file = self.cfg.state_dir / self.AS_BEFORE
        try:
            before = json.loads(file.read_text(encoding="utf-8"))
            file.unlink()
            how = before["how"]
        except (OSError, ValueError, KeyError, TypeError):
            return False
        self._away_since = before.get("away")  # "While you were away" still tells what was done before the update
        if how == "small":
            self.show_small()
        elif how == "minimized":
            self.showMinimized()
        elif how != "hidden" or not self.tray:
            self.setAttribute(Qt.WA_ShowWithoutActivating, True)
            self.show()
            self.setAttribute(Qt.WA_ShowWithoutActivating, False)
        return True
