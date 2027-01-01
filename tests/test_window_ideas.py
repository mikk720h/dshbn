"""Queue columns to hide, failed rows in red, statuses explained, the version by the name, what is left of
the disc, the guide's window and asking Windows to wait with a restart."""

import json
import os
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from tests import POWER_CALLS
from tests.test_window_fit import HAVE_QT, WindowFitTests as _Base

if HAVE_QT:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMessageBox

from discrip import pipeline, playlist, power
from discrip.jobqueue import DONE, FAILED, PENDING, RUNNING, Job


def job(label, status=PENDING, **kw):
    j = Job(src="/none/a.mkv", dst=f"/none/{label}.mkv", preset_file="p", preset_name="n", label=label, **kw)
    j.status = status
    return j


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowIdeasTests(_Base):
    def with_jobs(self, *jobs):
        win = self.open()
        win.queue.jobs[:] = jobs
        win.refresh_queue()
        return win

    def test_hidden_columns_are_remembered(self):
        win = self.open()
        menu = win.queue_columns.menu()
        acts = {a.text(): a for a in menu.actions()}
        self.assertFalse(acts["Name"].isEnabled())           # the name always stays
        acts["Size"].setChecked(False)
        self.assertTrue(win.queue_table.isColumnHidden(3))
        self.close(win)
        again = self.open()
        self.assertTrue(again.queue_table.isColumnHidden(3))
        self.assertFalse(again.queue_table.isColumnHidden(2))
        again.queue_columns.show_all()
        self.assertEqual(json.loads(again.queue_columns.path.read_text())["queue"], [])

    def test_hidden_column_keeps_its_width_when_headers_are_dragged(self):
        from discrip.gui.resizing import _Header
        win = self.with_jobs(job("Alien"))
        h = win.queue_table.horizontalHeader()
        win.queue_columns.show(5, False)
        rec = _Header(h)
        rec.freeze()
        rec.apply(rec.sizes())
        rec.reset()
        win.queue_columns.show(5, True)
        self.assertGreater(h.sectionSize(5), 10)

    def test_failed_row_is_red_until_it_is_retried(self):
        j = job("Alien", FAILED, error="HandBrake stopped")
        win = self.with_jobs(j, job("Aliens"))
        table = win.queue_table
        red = "#d23f3f"
        self.assertEqual({table.item(0, c).foreground().color().name() for c in range(7)}, {red})
        self.assertNotEqual(table.item(1, 1).foreground().color().name(), red)
        self.assertIn("HandBrake stopped", table.item(0, 0).toolTip())
        j.status, j.error = PENDING, ""
        win.refresh_queue()
        self.assertIsNone(table.item(0, 1).data(Qt.ForegroundRole))

    def test_statuses_are_explained(self):
        win = self.with_jobs(job("A", RUNNING), job("B"), job("C", DONE, stage=""))
        tip = lambda r: win.queue_table.item(r, 0).toolTip()  # noqa: E731
        self.assertEqual(tip(0), "Encoding now.")
        self.assertIn("1 encode before it", tip(1))
        self.assertIn("in your library", tip(2))
        win.queue._ripping = 1
        win.refresh_queue()
        self.assertIn("Waiting for the disc", tip(1))
        win.queue._ripping = 0
        with mock.patch("discrip.proc.user_paused", return_value=True):
            win.refresh_queue()
        self.assertIn("press Resume", tip(1))

    def test_version_says_newest_only_when_github_answered(self):
        from discrip import __version__
        from discrip.selfupdate import Update
        win = self.open()
        win.resize(1400, 900)                                # room for all the words
        self.assertEqual(win.version_btn.text(), f"v{__version__}")
        win._version_checked = True
        win._show_version()
        self.assertIn("newest", win.version_btn.text())
        win._self_update = Update(__version__, "9.9", 3)
        win._show_version()
        self.assertIn("new version ready", win.version_btn.text())
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No), \
                mock.patch.object(win, "install_new_things") as install:
            win._version_clicked()
        install.assert_not_called()
        win._self_update = None

    def test_version_stays_in_a_narrow_window(self):
        from discrip import __version__
        from discrip.selfupdate import Update
        win = self.open()
        win.series_btn.setChecked(True)                      # the most buttons a narrow window can have
        for width in (1400, 1250, 950, 900, 1400):
            for update in (None, Update(__version__, "9.9", 3)):
                win._self_update = update
                win.resize(width, 900)
                win._show_version()
                win._show_need_drive()
                for _ in range(5):                           # a box in a box settles in a few rounds
                    self.app.processEvents()
                btn = win.version_btn
                with self.subTest(width=width, update=update):
                    self.assertTrue(btn.isVisible())
                    self.assertIn(f"v{__version__}", btn.text())
                    self.assertEqual("new version" in btn.text(), update is not None)
                    self.assertGreaterEqual(btn.width(), btn.fontMetrics().horizontalAdvance(btn.text()))
        win._self_update = None

    def test_what_is_left_of_the_disc(self):
        win = self.open()
        gb = 1024 ** 3
        win.on_rip_sizes((4 * gb, 8 * gb))
        win._count_disc_left(0.5, 600)                       # 2 GB in 10 minutes: 8 GB more take 40
        self.assertEqual(win._disc_left, (10 * gb, 3000))
        self.assertTrue(win._disc_left_text().startswith("10.00 GB · "))
        win.on_rip_sizes((0, 0))
        self.assertEqual(win._disc_left_text(), "")

    def test_guide_opens_with_chapters_and_search(self):
        win = self.open()
        win.show_guide()
        g = win._guide
        self.assertGreater(g.chapters.topLevelItemCount(), 3)
        g.search.setText("Subtitle Edit")
        self.assertIn("places", g.found.text())
        first = g.text.textCursor().position()
        g.find()
        self.assertGreater(g.text.textCursor().position(), first)
        g.search.setText("no such words here")
        self.assertEqual(g.found.text(), "Not in the guide")
        g.go_to(g.chapters.topLevelItem(2).data(0, Qt.UserRole))
        g.close()

    def test_windows_is_asked_to_wait_only_while_working(self):
        win = self.open()
        self.assertFalse(win._restart_guard.active)
        real, win.worker = win.worker, SimpleNamespace(busy=True)
        win._hold_windows()
        self.assertIn("encoding", win._restart_guard.reason)
        win.worker = SimpleNamespace(busy=False)
        win._hold_windows()
        self.assertFalse(win._restart_guard.active)
        win.worker = real

    def asked(self, win, flags=0, idle=1.0):
        """Windows asks to shut down: what DiscRip answers, once it has had a moment."""
        with mock.patch.object(power, "idle_seconds", return_value=idle):
            said_no = win._windows_asks(flags)
        self.app.processEvents()
        return said_no

    def working(self):
        win = self.open()
        self.busy = True
        patch = mock.patch.object(type(win.worker), "busy", property(lambda w: self.busy))
        patch.start()
        self.addCleanup(patch.stop)
        return win

    def test_shutdown_is_refused_and_done_later(self):
        POWER_CALLS.clear()
        win = self.working()
        self.assertTrue(self.asked(win))
        self.assertTrue(win.shutdown_box.isChecked())
        win.refresh_queue()
        self.assertEqual(POWER_CALLS, [])                    # still encoding
        self.busy = False
        win.refresh_queue()
        self.assertEqual(len(POWER_CALLS), 1)                # done: DiscRip shuts the PC down
        self.assertFalse(self.asked(win))                    # and doesn't stop its own shutdown
        self.busy = True                               # new work during the countdown
        win.refresh_queue()
        self.assertEqual(len(POWER_CALLS), 2)                # the countdown is stopped ...
        self.assertTrue(win.shutdown_box.isChecked())        # ... and comes back later
        win.shutdown_box.setChecked(False)

    @unittest.skipUnless(os.name == "nt" and os.environ.get("QT_QPA_PLATFORM") == "windows",
                         "needs real windows: set QT_QPA_PLATFORM=windows")
    def test_the_answer_windows_itself_gets(self):
        """Windows' own question, sent only to this test's window: nothing is shut down."""
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32")
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.SendMessageW.restype = ctypes.c_ssize_t
        user32.ShutdownBlockReasonQuery.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        win = self.working()
        hwnd = int(win.winId())
        with mock.patch.object(power, "idle_seconds", return_value=1.0):
            for how in (win.show, win.hide):                            # also while DiscRip is only a tray icon
                how()
                self.app.processEvents()
                self.assertEqual(user32.SendMessageW(hwnd, 0x0011, 0, 0), 0)
        self.app.processEvents()
        self.assertTrue(win.shutdown_box.isChecked())
        text, size = ctypes.create_unicode_buffer(512), wintypes.DWORD(512)
        self.assertTrue(user32.ShutdownBlockReasonQuery(hwnd, text, ctypes.byref(size)))
        self.assertIn("encoding", text.value)
        win.shutdown_box.setChecked(False)
        self.busy = False
        self.assertEqual(user32.SendMessageW(hwnd, 0x0011, 0, 0), 1)

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_discrip_is_asked_before_the_programs_it_starts(self):
        code = ("import ctypes; from ctypes import wintypes as w; a, b = w.DWORD(), w.DWORD(); "
                "ctypes.windll.kernel32.GetProcessShutdownParameters(ctypes.byref(a), ctypes.byref(b)); print(a.value)")
        asked = "from discrip import power; power.asked_first(); "
        run = lambda c: subprocess.run([sys.executable, "-c", c], capture_output=True, text=True).stdout.split()  # noqa: E731
        mine, child = run(asked + code + f"; import subprocess, sys; print(subprocess.run([sys.executable, '-c', {code!r}],"
                          " capture_output=True, text=True).stdout)")
        self.assertEqual(int(mine), 0x3FF)
        self.assertLess(int(child), 0x3FF)

    def test_nothing_to_finish_lets_windows_go(self):
        win = self.open()
        self.assertFalse(self.asked(win))
        self.assertFalse(win.shutdown_box.isChecked())

    def test_refused_without_a_shutdown_later(self):
        win = self.working()
        for flags, idle in ((power.LOGOFF, 1.0), (power.CLOSE_APP, 1.0), (0, 3600.0)):     # the last: an update at night
            self.assertTrue(self.asked(win, flags, idle))
            self.assertFalse(win.shutdown_box.isChecked())
        self.assertFalse(self.asked(win, power.CRITICAL))    # "Shut down anyway"

    def test_waiting_encodes_hold_the_shutdown_but_not_without_the_library(self):
        j = job("Alien")
        win = self.with_jobs(j)
        win.worker.stop()
        j.status, j.away = PENDING, False
        self.assertIn("encoding", win._working_on())
        j.away = True
        self.assertEqual(win._working_on(), "")

    def test_shutdown_windows_did_not_take_is_tried_again(self):
        win = self.working()
        self.asked(win)
        self.busy = False
        with mock.patch.object(power, "schedule_shutdown", return_value=False) as ask:
            win.refresh_queue()
            win.refresh_queue()
            self.assertEqual(ask.call_count, 1)              # not every two seconds
            self.assertTrue(win.shutdown_box.isChecked())
            win._shutdown_again = 0.0
            win.refresh_queue()
            self.assertEqual(ask.call_count, 2)
        win.shutdown_box.setChecked(False)


for _name in [n for n in dir(_Base) if n.startswith("test_")]:      # the base class's own tests run in its module
    setattr(WindowIdeasTests, _name, None)


class RipSizesTests(unittest.TestCase):
    def title(self, tid, size):
        return SimpleNamespace(id=tid, size_bytes=size)

    def test_pieces_count_once_and_ready_titles_not(self):
        big = self.title(0, 100)
        a, b = (playlist.TitlePart(100 + i, {}, [], parent_id=0, index=i) for i in range(2))
        other = self.title(1, 40)
        sc = SimpleNamespace(info=SimpleNamespace(titles=[big, other]), stats={})
        self.assertEqual(pipeline._rip_sizes(sc, [a, b, other]), (100, 40))
        sc.stats["at_once"] = {1: "file"}
        self.assertEqual(pipeline._rip_sizes(sc, [a, b, other]), (100, 0))
        other.size_bytes = 0
        sc.stats.clear()
        self.assertEqual(pipeline._rip_sizes(sc, [a, other]), (0, 0))


class RestartGuardTests(unittest.TestCase):
    def test_reason_set_and_cleared(self):
        g = power.RestartGuard()
        with mock.patch("sys.platform", "linux"):
            g.hold(1, "DiscRip is encoding.")
            self.assertTrue(g.active)
            g.hold(1, "")
            self.assertFalse(g.active)
            self.assertFalse(power.restart_waiting())


del _Base

if __name__ == "__main__":
    unittest.main()
