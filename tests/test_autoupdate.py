"""A newer DiscRip installs itself when nothing is going on, and never in the middle of something."""

import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from discrip import notes, selfupdate
from tests import test_gui
from tests.test_gui import HAVE_QT


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class AutoUpdateTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: test_gui.GuiTests.setUpClass.__func__(cls))
    wait = test_gui.GuiTests.wait

    def setUp(self):
        test_gui.GuiTests.setUp(self)
        self.wait(lambda: "THE_MATRIX" in self.win.drive_status.text())
        idle = mock.patch("discrip.power.idle_seconds", return_value=3600)
        self.idle = idle.start()
        self.addCleanup(idle.stop)
        self.win.auto_timer.stop()                                    # the test ticks
        self.win._self_update = selfupdate.Update("0.8.5", "0.8.6", 1)
        self.wait(lambda: not self.busy_threads())

    def tearDown(self):
        test_gui.GuiTests.tearDown(self)

    @staticmethod
    def busy_threads():
        from discrip.gui.autoupdate import WORKING
        return [t.name for t in threading.enumerate() if t.name in WORKING]

    def tick(self, quiet=True) -> bool:
        """One look; True when DiscRip closes to update. `quiet`: nothing went on for long enough already."""
        win = self.win
        if quiet:
            win._quiet_since -= 1000
        with mock.patch.object(win, "close") as close:
            win._auto_tick()
            self.app.processEvents()
        went = close.called
        self.assertEqual(went, win._auto_updating)
        return went

    def undo(self):
        self.win._auto_updating = self.win._update_on_quit = self.win._quitting = False
        (self.win.cfg.state_dir / self.win.TRIED).unlink(missing_ok=True)

    def test_it_updates_after_a_quiet_while(self):
        self.assertFalse(self.tick(quiet=False))
        self.assertTrue(self.tick())
        self.assertTrue(self.win._update_on_quit and self.win._quitting)
        self.undo()

    def test_the_folder_on_this_pc_goes_first(self):
        win = self.win
        win._started_on = "old"

        def look(newer, problem=""):
            win._looked_at -= 61
            with mock.patch.object(selfupdate, "source_dir", return_value=self.dir), \
                    mock.patch.object(selfupdate, "folder_newer", return_value=newer) as asked, \
                    mock.patch.object(selfupdate, "opens", return_value=problem):
                win._auto_tick()
                self.wait(lambda: not win._looking_here)
            return asked.called
        win._self_update = None
        self.assertTrue(look(""))
        self.assertFalse(self.tick())
        with mock.patch.object(type(win), "busy", return_value=True):
            self.assertFalse(look("new"))                             # only while nothing goes on
        look("half", "SyntaxError")                                   # one that can't open: this one stays
        self.assertFalse(self.tick())
        look("new")
        win._self_update = selfupdate.Update("0.8.5", "0.8.6", 1)     # GitHub has one too: this PC's goes first
        self.assertIn("new version", win.version_btn.text())
        win._quiet_since = time.monotonic()
        self.assertFalse(self.tick(quiet=False))
        self.assertTrue(self.tick())
        self.assertTrue(win.restart_after)
        self.assertFalse(win._update_on_quit)                         # nothing is fetched
        self.undo()
        win.restart_after, win._local_new = False, ""

    def test_github_is_only_asked_when_you_click(self):
        win = self.win
        win._self_update = None
        with mock.patch.object(selfupdate, "source_dir", return_value=self.dir), \
                mock.patch.object(selfupdate, "look", return_value=(None, "")) as look:
            win.self_update_timer.timeout.emit()
            self.assertFalse(self.tick())
            look.assert_not_called()
            win._version_clicked()
            self.wait(lambda: not win._looking_for_update)
            look.assert_called_once()

    def test_a_click_finds_a_newer_folder_on_this_pc(self):
        win = self.win
        win._self_update, win._started_on = None, "old"
        with mock.patch.object(selfupdate, "source_dir", return_value=self.dir), \
                mock.patch.object(selfupdate, "folder_newer", return_value="new"), \
                mock.patch.object(selfupdate, "opens", return_value=""), \
                mock.patch.object(selfupdate, "look", return_value=(None, "")) as look, \
                mock.patch.object(win, "restart_discrip") as restart:
            win._version_clicked()
            self.wait(lambda: not win._looking_for_update)
            restart.assert_called_once()
            look.assert_not_called()
        win._local_new = ""

    def test_one_click_asks_about_one_on_github(self):
        win, new = self.win, self.win._self_update
        win._self_update = None
        with mock.patch.object(selfupdate, "source_dir", return_value=self.dir), \
                mock.patch.object(selfupdate, "folder_newer", return_value=""), \
                mock.patch.object(selfupdate, "look", return_value=(new, "")), \
                mock.patch("discrip.gui.mainwindow.QMessageBox.question") as question:
            win._version_clicked()
            self.wait(lambda: not win._looking_for_update)
            question.assert_called_once()

    def test_a_newer_folder(self):
        import subprocess
        root = self.dir / "copy"

        def git(*a):
            return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True,
                                  capture_output=True, text=True).stdout.strip()
        root.mkdir()
        git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "1")
        one = git("rev-parse", "HEAD")
        self.assertEqual(selfupdate.folder_newer(one, root), "")
        git("commit", "-q", "--allow-empty", "-m", "2")
        two = git("rev-parse", "HEAD")
        self.assertEqual(selfupdate.folder_newer(one, root), two)
        git("reset", "-q", "--hard", one)
        self.assertEqual(selfupdate.folder_newer(two, root), "")      # an older one isn't an update
        self.assertIn("discrip", selfupdate.opens(root))              # nothing in it to open
        from pathlib import Path
        self.assertEqual(selfupdate.opens(Path(selfupdate.__file__).parent.parent), "")

    def test_nothing_new_or_switched_off(self):
        win = self.win
        new, win._self_update = win._self_update, None
        self.assertFalse(self.tick())
        win._self_update = new
        win.cfg.behavior.auto_update = False
        self.assertFalse(self.tick())
        self.assertIn("Click to close DiscRip", (win._show_version(), win.version_btn.toolTip())[1])
        win.cfg.behavior.auto_update = True
        self.assertIn("by itself", (win._show_version(), win.version_btn.toolTip())[1])
        win._auto_declined = "0.8.6"                                  # "Don't update"
        self.assertFalse(self.tick())
        win._self_update = selfupdate.Update("0.8.5", "0.8.7", 2)     # a later one is another matter
        self.assertTrue(self.tick())
        self.undo()

    def test_it_waits_for_whatever_goes_on(self):
        from PySide6.QtWidgets import QDialog
        win = self.win

        def waits(what):
            self.assertFalse(self.tick(), what)
            self.assertFalse(win._quitting)
        for status in ("pending", "running"):
            with mock.patch.object(win, "queue", SimpleNamespace(jobs=[SimpleNamespace(status=status)])):
                waits(status)
        for name in ("busy", "scanning"):
            with mock.patch.object(type(win), name, return_value=True):
                waits(name)
        for name, value in (("_disc", {"ready": True}), ("rip_at", object()), ("_rip_suspect", "The rip failed"),
                            ("_finishing_rip", True), ("_update_when_done", True)):
            before = getattr(win, name, None)
            setattr(win, name, value)
            waits(name)
            setattr(win, name, before)
        win.shutdown_box.setChecked(True)
        waits("shut down")
        win.shutdown_box.setChecked(False)
        go = threading.Event()
        t = threading.Thread(target=go.wait, name="danish-subtitles")
        t.start()
        waits("subtitles")
        go.set()
        t.join()
        d = QDialog(win)
        d.show()
        waits("a window")
        d.close()
        self.idle.return_value = 3
        with mock.patch("discrip.gui.autoupdate.QApplication.activeWindow", return_value=win):
            waits("in use")
        self.assertFalse(self.tick(quiet=False))                      # and then the quiet while starts over
        self.assertTrue(self.tick())
        self.undo()

    def test_an_update_that_fails_is_not_tried_over_and_over(self):
        from discrip.gui.mainwindow import MainWindow
        win, state = self.win, self.win.cfg.state_dir
        self.assertTrue(self.tick())
        with mock.patch("PySide6.QtWidgets.QApplication.quit"), \
                mock.patch.object(selfupdate, "apply", return_value=(False, "no internet")), \
                mock.patch("discrip.gui.mainwindow.QMessageBox.warning") as warning:
            win.shutdown()
        warning.assert_not_called()                                   # nobody may be there to press OK
        self.assertTrue(win.restart_after)
        self.assertIn("no internet", notes.load(state)[0]["text"])
        started = win._started_on
        win.deleteLater()
        self.win = win = MainWindow(self.cfg)
        win.auto_timer.stop()
        self.wait(lambda: not self.busy_threads())
        win._started_on, win._self_update = started, selfupdate.Update("0.8.5", "0.8.6", 1)
        self.assertFalse(self.tick())
        tried = json.loads((state / win.TRIED).read_text())
        (state / win.TRIED).write_text(json.dumps({**tried, "at": tried["at"] - 25 * 3600}))
        self.assertTrue(self.tick())                                  # a day later
        self.undo()

    def test_the_window_opens_as_it_was(self):
        win, file = self.win, self.win.cfg.state_dir / self.win.AS_BEFORE
        self.assertFalse(win._open_as_before())                       # opened by you: the normal way
        win.showMinimized()
        win._away_since = "2026-12-30 03:00:00"
        self.assertTrue(self.tick())
        self.undo()
        win.showNormal()
        win._away_since = None
        win.open_window()
        self.assertTrue(win.isMinimized())
        self.assertEqual(win._away_since, "2026-12-30 03:00:00")
        self.assertFalse(file.exists())
        win.showNormal()
        win.show_small()
        win._keep_as_before()
        win._small.hide()
        win.open_window()
        self.assertTrue(win._small.isVisible())
        self.assertFalse(win.isVisible())
        win._small.close()


if __name__ == "__main__":
    unittest.main()
