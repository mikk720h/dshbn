"""Progress on the taskbar button and the count on the icon by the clock."""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtWidgets import QApplication
    from discrip.gui import taskbar
except ImportError:                                     # pragma: no cover
    raise unittest.SkipTest("no PySide6")


class TaskbarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_what_the_button_shows(self):
        f = taskbar.progress_state
        self.assertEqual(f(None, None), (taskbar.NONE, 0.0))
        self.assertEqual(f(0.4, 0.9), (taskbar.NORMAL, 0.4))               # the rip first
        self.assertEqual(f(None, 0.9), (taskbar.NORMAL, 0.9))
        self.assertEqual(f(0.0, None, scanning=True)[0], taskbar.BUSY)
        self.assertEqual(f(0.4, None, paused=True), (taskbar.PAUSED, 0.4))
        self.assertEqual(f(0.4, None, trouble=True), (taskbar.ERROR, 0.4))

    def test_a_windows_without_it_is_no_problem(self):
        bar = taskbar.TaskbarProgress()
        bar._off = False
        with mock.patch.object(bar, "_open", side_effect=OSError("no taskbar")) as opened:
            bar.show(1, taskbar.NORMAL, 0.5)
            bar.show(1, taskbar.NORMAL, 0.6)
        opened.assert_called_once()                                        # not tried again and again

    def test_a_pinned_discrip_opens_discrip(self):
        got = dict(taskbar.pin_details("C:/My films/Start DiscRip.bat", "C:/My films/DiscRip.ico"))
        self.assertEqual(sorted(got.values()), ['"C:/My films/Start DiscRip.bat"', "C:/My films/DiscRip.ico,0",
                                                "DiscRip", taskbar.APP_ID])

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_windows_takes_the_details(self):
        from PySide6.QtWidgets import QWidget
        if self.app.platformName() != "windows":
            self.skipTest("needs a real window")
        w = QWidget()
        self.assertTrue(taskbar.set_pin(int(w.winId()), "C:/a.bat", "C:/a.ico"))

    def test_the_count_is_drawn(self):
        from discrip.gui.mainwindow import disc_icon
        plain = disc_icon()
        self.assertIs(taskbar.count_icon(plain, 0), plain)
        image = lambda icon: icon.pixmap(32, 32).toImage()                 # noqa: E731
        three, twelve = image(taskbar.count_icon(plain, 3)), image(taskbar.count_icon(plain, 12))
        self.assertNotEqual(three, image(plain))
        self.assertNotEqual(three, twelve)                 # (a wider box, also where the test has no fonts)


class WindowTests(unittest.TestCase):
    def test_the_window_tells_both(self):
        from discrip.gui.mainwindow import MainWindow
        from discrip.jobqueue import PENDING, RUNNING
        icons, tips, shown = [], [], []
        win = SimpleNamespace(
            rip_thread=None, rip_bar=SimpleNamespace(value=lambda: 0, maximum=lambda: 1000),
            enc_bar=SimpleNamespace(value=lambda: 250), _stuck="", _rip_trouble="", _tray_count=0, winId=lambda: 7,
            tray=SimpleNamespace(setIcon=icons.append, setToolTip=tips.append),
            _taskbar=SimpleNamespace(show=lambda *a: shown.append(a)))
        jobs = [SimpleNamespace(status=s) for s in (RUNNING, PENDING, PENDING)]
        QApplication.instance() or QApplication([])
        MainWindow._show_outside(win, jobs)
        MainWindow._show_outside(win, jobs)
        self.assertEqual(shown[0], (7, taskbar.NORMAL, 0.25))
        self.assertEqual(tips, ["DiscRip: 2 encodes waiting"])             # drawn again only when it changes
        MainWindow._show_outside(win, [])
        self.assertEqual((shown[-1][1], tips[-1], len(icons)), (taskbar.NONE, "DiscRip", 2))


if __name__ == "__main__":
    unittest.main()
