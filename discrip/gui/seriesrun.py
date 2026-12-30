"""Start a series: press it once, then only swap the discs. Every disc you put in starts just as if you had
pressed Rip disc yourself: the same scan, the same questions, the same names. Nothing is decided for you
because the disc is one of several. A film, or a disc of another series, is asked about first."""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from contextlib import contextmanager

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QMessageBox, QPushButton

from discrip import seasonhelp, selfupdate
from discrip.gui.helpers import keep_on_top
from discrip.jobqueue import DONE, FAILED
from discrip.logsetup import log

TIP_OFF = ("Rip a whole series: press once, then only swap the discs. Each new disc starts by itself and asks the "
           "same as when you press Rip disc")
TIP_ON = "Every disc of a series you put in starts by itself. Press to stop that; the disc being ripped goes on"


class _OnTop(QObject):
    """While it lives, every window with a question that opens is put in front of all other programs' windows,
    and kept there: once a second it goes in front again, also when another window that stays on top covers it or
    DiscRip was minimized."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.again)
        self.timer.start(1000)
        QApplication.instance().installEventFilter(self)

    def stop(self):
        QApplication.instance().removeEventFilter(self)
        self.timer.stop()
        self.deleteLater()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Show and isinstance(obj, QDialog) and obj.isWindow() \
                and not obj.windowFlags() & Qt.WindowStaysOnTopHint:
            QTimer.singleShot(0, obj, self.again)              # once it is really there
        return False

    def again(self):
        box = QApplication.activeModalWidget()
        if not isinstance(box, QDialog) or QApplication.activePopupWidget() is not None:    # a list is open in it
            return
        if self.win.isMinimized() or not self.win.isVisible():   # the question goes away with its window
            self.win.show_normal()
        if sys.platform == "win32" or not box.windowFlags() & Qt.WindowStaysOnTopHint:
            keep_on_top(box, True)


class SeriesRun:
    """Mixed into MainWindow."""

    def _make_series_button(self):
        self._disc_done = ""        # the disc still in the drive: "ripped", "tried" (stopped, sent back) or not yet
        self._series_waking = None                 # what was kept over a restart, until the drive is seen
        self._series_follows = None                # (show, season) that was finished while this was on
        self.series_btn = QPushButton("Start a series")
        self.series_btn.setCheckable(True)
        self.series_btn.setToolTip(TIP_OFF)
        self.series_btn.toggled.connect(self.series_toggled)
        self.wait_box = QCheckBox("Update when everything is done")
        self.wait_box.setToolTip("As soon as a newer DiscRip is ready and everything is ripped and encoded, DiscRip updates "
                                 "and opens again by itself, once.\nWhile Start a series is on, the next disc you put in "
                                 "waits for that update and then starts by itself. Untick it to start the disc now")
        self.wait_box.setVisible(selfupdate.source_dir() is not None)     # the built program can't update itself
        self.wait_box.toggled.connect(self._wait_toggled)
        self._show_checked = None                  # (finished season, encodes done) when the whole show was looked at last
        self._show_check = None                    # ... that is being looked at now
        self._show_check_after = 0.0
        self._newer_folder = False                 # DiscRip's folder is newer than the DiscRip that is open
        self._wait_ticks = 0
        self.wait_timer = QTimer(self)
        self.wait_timer.timeout.connect(self._wait_tick)

    @property
    def series_on(self) -> bool:
        return self.series_btn.isChecked()

    def series_toggled(self, on: bool):
        self.series_btn.setText("Stop the series" if on else "Start a series")
        self.series_btn.setToolTip(TIP_ON if on else TIP_OFF)
        self._series_follows = self._show_checked = None
        if not on:
            self.rip_label.setText(self.rip_label.text().replace(self.WAITS, self.PRESS))      # a disc that waited
            log.info("Series: a new disc no longer starts by itself.")
            return
        log.info("Series: every disc of a series you put in now starts by itself, until you press Stop the series.")
        if self.mode == "movie":
            self.mode_group.button(0).setChecked(True)          # Detect
        disc = next((d for d in self.drives if d.source == self.source), None)
        if disc is not None and disc.has_disc and self._disc_done != "ripped":
            self._disc_done = ""                                # a disc you stopped before: now you ask for it
            self.series_disc_in(asked=True)
        elif not self.busy():
            self.statusBar().showMessage("Put the next disc in: it starts by itself.", 8000)

    WAITS = "It starts by itself after the next update. Press Rip disc to rip it now."
    PRESS = "Press Rip disc to rip it."

    @property
    def series_waits(self) -> bool:
        """Start a series: a disc that goes in waits for the next update."""
        return self.series_on and self.wait_box.isChecked()

    def _wait_toggled(self, on: bool):
        if on:
            log.info("DiscRip updates itself once, when a newer one is ready and everything is done%s.",
                     "; the next disc of the series waits for that" if self.series_on else "")
            self._wait_ticks = 0
            self.wait_timer.start(5000)
            self._wait_tick()
            return
        self.wait_timer.stop()
        if not self._quitting:
            log.info("DiscRip no longer waits for an update.")
        if self.series_on and not self._quitting:
            disc = next((d for d in self.drives if d.source == self.source), None)
            if disc is not None and disc.has_disc:
                self.series_disc_in()

    def _wait_tick(self):
        """Look for a newer DiscRip, and get it as soon as nothing is ripped, encoded, checked, scanned or asked."""
        if not self.wait_box.isChecked() or self._quitting:
            return
        if self._self_update is None and not self._newer_folder and not self._local_new:
            if self._wait_ticks == 0:                  # you ticked the box: GitHub is asked once
                self.look_for_update(asked=True)
            self._wait_ticks += 1
            self._look_here(time.monotonic())          # and then only the folder on this PC
            return
        if self._work_left() or any(t.name == "episode-check" for t in threading.enumerate()):
            return                                     # the discs so far are finished first
        if self.scanning() or getattr(self, "_finishing_rip", False) or self.rip_at is not None \
                or self.shutdown_box.isChecked() \
                or QApplication.activeModalWidget() is not None:
            return
        log.info("A newer DiscRip is ready: it is updated now, and then it opens again.")
        self._update_on_quit = self._quitting = True
        QTimer.singleShot(0, self.close)

    SERIES_FILE = "series-on.json"

    def _keep_series_on(self, restarting: bool):
        """DiscRip closes. When it opens again by itself (an update between two discs), Start a series is still
        on: where the show is, is kept with its session; this keeps the rest. So is the tick that waits for an update,
        until that update is in."""
        waits = self.wait_box.isChecked() and not self._update_on_quit
        if not (restarting and (self.series_on or waits)):
            return
        disc = next((d for d in self.drives if d.source == self.source), None)
        keep = {"on": self.series_on, "follows": self._series_follows,
                "done": (disc.disc_name if disc else "") if self._disc_done else None,
                "waits": waits}
        try:
            self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
            (self.cfg.state_dir / self.SERIES_FILE).write_text(json.dumps(keep), encoding="utf-8")
        except OSError as exc:
            log.warning("Start a series will be off after the restart: %s", exc)

    def _series_on_again(self):
        file = self.cfg.state_dir / self.SERIES_FILE
        try:
            keep = json.loads(file.read_text(encoding="utf-8"))
            file.unlink()
        except (OSError, ValueError):
            return
        self.wait_box.setChecked(bool(keep.get("waits")))
        if not keep.get("on", True):
            return
        self.series_btn.setChecked(True)           # no drive is known yet, so nothing starts here
        self._series_follows = tuple(keep.get("follows") or ()) or None
        self._series_waking = keep
        log.info("Start a series is still on after the restart: put the next disc in.")

    def _series_wakes(self, drive):
        """The first look at the drive after the restart: the disc that was ripped before it doesn't start
        again; one you put in meanwhile does."""
        keep, self._series_waking = self._series_waking, None
        if keep.get("done") is not None and keep["done"] == drive.disc_name:
            self._disc_done = "ripped"
        else:
            self.series_disc_in()

    def _drive_letter(self) -> str:
        d = next((d for d in self.drives if d.source == self.source), None)
        return ((d.device if d else "") or "")[:1].upper()

    def _note_disc_done(self, result):
        """A rip is over. Windows can announce the disc again while it stays in the drive: that must not start it
        again. A disc that came out (or was swapped) already is another matter."""
        letter = self._drive_letter()
        out = letter in self._left or letter in self._arrived
        self._disc_done = "" if out else "ripped" if result is not None and result.ripped else "tried"

    def _note_season_done(self, result):
        """The season is complete, so its session is ended; the next disc is guessed to be the season after it."""
        done = getattr(result, "season_done", "") if result is not None else ""
        if self.series_on and result is not None and result.ripped:
            self._series_follows = next(((s.show, s.season) for s in self._store().all()
                                         if done and done == f"{s.show} season {s.season}"), None)

    def _show_is_busy(self, show: str) -> bool:
        """Something of the show is still to encode, or waits for you. (One that failed isn't in the library.)"""
        of_show = re.compile(re.escape(show) + r" S\d")
        return any(j.status not in (DONE, FAILED) and of_show.match(j.label or "") for j in list(self.queue.jobs))

    def _disc_waits(self) -> bool:
        """A disc is in the drive that starts after the next update."""
        disc = next((d for d in self.drives if d.source == self.source), None)
        return self.series_waits and disc is not None and disc.has_disc and not self._disc_done

    def _may_end_series(self, season) -> bool:
        """`season` (show, number) was the last one finished, and nothing goes on that still belongs to the series: no
        rip, no disc that waits for an update, no encode of the show."""
        return (self.series_on and season is not None and season == self._series_follows and not self._quitting
                and not self._disc_waits() and not self.busy() and not getattr(self, "_finishing_rip", False)
                and not (self.worker and self.worker.busy) and not self._show_is_busy(season[0]))

    def _check_series_end(self):
        """A season was finished: once its last file is in the library, look whether that was the whole show. Then the
        series ends by itself. Looking is done in the background, again only when more files are done."""
        season = self._series_follows
        now = (season, sum(j.status == DONE for j in self.queue.jobs))
        if self._show_check is not None or now == self._show_checked or time.monotonic() < self._show_check_after \
                or not self._may_end_series(season):
            return
        store = self._store()
        session = next((s for s in store.all() if (s.show, s.season) == season), None)
        if session is None:
            return
        self._show_check, cfg, result = season, self.cfg, []

        def work():
            try:
                result.append(seasonhelp.show_complete(cfg, store, session))
            except Exception as exc:  # noqa: BLE001 - asked again later
                log.info("Is %s complete? %s", season[0], exc)
        t = threading.Thread(target=work, name="show-complete", daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(300, poll)
                return
            self._show_check = None
            complete = result[0] if result else None
            if complete is None:                       # no answer: again in ten minutes
                self._show_check_after = time.monotonic() + 600
            elif not complete:
                self._show_checked = now
            elif self._may_end_series(season):         # else a disc went in meanwhile: looked at again after it
                self._end_series(season[0])
        QTimer.singleShot(300, poll)

    def _end_series(self, show: str):
        log.info("Series: every episode of %s is in your library, so the series is done.", show)
        self.series_btn.setChecked(False)
        self.statusBar().showMessage(f"{show} is complete: the series is done.", 15000)
        self.notify("Series complete", f"Every episode of {show} is in your library. The series is done.")

    def series_disc_in(self, asked: bool = False) -> bool:
        """A disc went in. True: its rip was started, as a press on Rip disc would. `asked`: you pressed Start a
        series with the disc in the drive, so it doesn't wait for an update."""
        if not self.series_on or (self.series_waits and not asked) or self._disc_done or self.busy() \
                or self.no_drive or self.rip_at is not None:
            return False
        self.start_rip(series_only=True)
        return self.busy()

    @contextmanager
    def questions_on_top(self):
        """What DiscRip asks in here stays in front of everything while Start a series is on: the disc started by
        itself, so you may be busy with something else."""
        top = _OnTop(self) if self.series_on else None
        try:
            yield
        finally:
            if top is not None:
                top.stop()

    def series_cancelled(self, req):
        """Cancel in a question: the series stops, and the disc isn't ripped. Once some of the disc is ripped, the
        rest of it still is."""
        log.info("Series: stopped, as you pressed Cancel%s", "." if req.early else "; the disc being ripped goes on.")
        req.cancelled = True
        if req.early:
            self.stop.set()
        self.series_btn.setChecked(False)

    def ask_other_disc(self, what: str, show: str, unnamed: bool) -> str:
        """The disc isn't one of the series: start it, or go back to the series? Closing the box goes back.
        "It is <show>" is only there when the disc has no name of its own to read."""
        box = QMessageBox(self)
        box.setWindowTitle("Not the same series" if show else "Not a series")
        box.setIcon(QMessageBox.Question)
        box.setTextFormat(Qt.PlainText)
        box.setText(f"This disc looks like {what}" + (f", not {show}." if show else ", not a series."))
        box.setInformativeText(("The disc has no readable name. " if unnamed else "") + "Do you want to start something new, or go back to "
                               + (f"{show} and finish it?" if show else "the series?"))
        new = box.addButton("Start something new", QMessageBox.AcceptRole)
        same = box.addButton(f"It is {show}", QMessageBox.ActionRole) if show and unnamed else None
        back = box.addButton(f"Back to {show or 'the series'}", QMessageBox.RejectRole)
        box.setDefaultButton(back)
        box.setEscapeButton(back)
        box.exec()
        clicked = box.clickedButton()
        return "new" if clicked is new else "same" if same is not None and clicked is same else "back"
