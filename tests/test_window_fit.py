"""The window: its size and place kept, keyboard shortcuts, the queue's search and folding, a window that
isn't full screen, and what's missing when a show's last disc is in."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

from tests.helpers import FIXTURES, stub_cmdline

PRESET = FIXTURES / "handbrake" / "my-preset.json"


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowFitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"DISCRIP_HOME": str(self.dir / "home"),
                                           "FAKE_MAKEMKV_SETTINGS": str(self.dir / "mk.conf")})
        env.start()
        self.addCleanup(env.stop)
        no_mount = mock.patch("discrip.discid.find_mount_point", return_value=None)
        no_mount.start()
        self.addCleanup(no_mount.stop)
        (self.dir / "config.toml").write_text(f"""[paths]
rip_dir = "rips"
output_dir = "movies"
series_dir = "tv"
makemkvcon = '{stub_cmdline("fake_makemkvcon.py")}'
handbrake = '{stub_cmdline("fake_handbrake.py")}'
mkvmerge = '{stub_cmdline("fake_mkvmerge.py")}'
[makemkv]
settings_file = '{self.dir / "mk.conf"}'
[handbrake]
preset_file = '{PRESET}'
preset_name = "My Preset"
[thediscdb]
enabled = false
[behavior]
check_playback = false
eject_when_done = false
""")
        from discrip.config import load_config
        self.cfg, _ = load_config(self.dir / "config.toml")
        self.windows = []

    def open(self):
        from discrip.gui.mainwindow import MainWindow
        win = MainWindow(self.cfg)
        win.show()
        self.app.processEvents()
        self.windows.append(win)
        return win

    def close(self, win):
        with mock.patch("PySide6.QtWidgets.QApplication.quit"):
            win.shutdown()
        win.deleteLater()
        self.app.processEvents()

    def tearDown(self):
        for w in self.windows:
            try:
                if not w._quitting:
                    self.close(w)
            except RuntimeError:
                pass

    def test_size_and_place_kept(self):
        win = self.open()
        win.resize(1111, 777)
        self.app.processEvents()
        self.close(win)
        self.assertTrue((self.cfg.state_dir / "window.json").is_file())
        import base64
        import json
        saved = base64.b64decode(json.loads((self.cfg.state_dir / "window.json").read_text())["geometry"])
        from discrip.gui.mainwindow import MainWindow
        with mock.patch.object(MainWindow, "restoreGeometry", return_value=True) as restore:
            self.open()
        self.assertEqual(bytes(restore.call_args[0][0]), saved)    # (the test screen is too small to show it)

    def test_opens_with_the_standard_pane_widths(self):
        win = self.open()
        for width in (1912, 1440, 1300):
            win.resize(width, 900)
            self.app.processEvents()
            sizes = win.studio_splitter.sizes()
            self.assertEqual((sizes[0], sizes[2]), (210, 260), width)
            win.studio_splitter.setSizes([400, 500, 400])       # dragged; another tab puts them back
            win.tabs.setCurrentIndex(1 - win.tabs.currentIndex())
            self.app.processEvents()
            self.assertEqual(win.studio_splitter.sizes(), sizes)

    def test_fills_the_screen_the_first_time_only(self):
        win = self.open()
        with mock.patch.object(win, "showMaximized") as full, mock.patch.object(win, "show") as show:
            win.open_window()                                    # nothing kept on this PC yet
            full.assert_called_once()
            show.assert_not_called()
            win._save_window()
            win.open_window()                                    # as you left it
            full.assert_called_once()
            show.assert_called_once()

    def test_shortcuts(self):
        win = self.open()
        from PySide6.QtGui import QShortcut
        keys = {s.key().toString() for s in win.findChildren(QShortcut)}
        for k in ("Ctrl+R", "Ctrl+P", "Ctrl+F", "Ctrl+1", "Del"):
            self.assertIn(k, keys)
        with mock.patch.object(win, "start_rip") as rip:
            sc = next(s for s in win.findChildren(QShortcut) if s.key().toString() == "Ctrl+R")
            win.rip_btn.setEnabled(False)
            sc.activated.emit()
            rip.assert_not_called()                # a greyed-out button stays greyed out

    def add_jobs(self, win, n_old=3, n_new=2):
        from discrip.jobqueue import DONE, PENDING, Job
        old = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 30 * 86400))
        jobs = []
        for i in range(n_old):
            jobs.append(Job(src=f"x{i}.mkv", dst=f"/tv/Matador/Matador - S01E{i + 1:02d}.mkv", preset_file="p",
                            preset_name="p", label=f"Matador S01E{i + 1:02d}", status=DONE, finished=old))
        for i in range(n_new):
            jobs.append(Job(src=f"y{i}.mkv", dst=f"/movies/Alien {i}.mkv", preset_file="p", preset_name="p",
                            label=f"Alien {i}", status=PENDING))
        win.queue.jobs = jobs
        win.refresh_queue()
        return jobs

    def visible_rows(self, win):
        return [win.queue_table.item(r, 1).text() for r in range(win.queue_table.rowCount())
                if not win.queue_table.isRowHidden(r)]

    def test_old_finished_folded_and_search(self):
        win = self.open()
        self.add_jobs(win)
        self.assertEqual(self.visible_rows(win), ["Alien 0", "Alien 1"])
        self.assertFalse(win.queue_older_btn.isHidden())
        self.assertEqual(win.queue_older_btn.text(), "Show 3 older")
        win.queue_older_btn.setChecked(True)
        self.assertEqual(len(self.visible_rows(win)), 5)
        win.queue_older_btn.setChecked(False)
        win.queue_search.setText("matador s01e02")      # a search finds folded ones too
        self.assertEqual(self.visible_rows(win), ["Matador S01E02"])
        win.queue_search.setText("")
        win.queue_filter.setCurrentText("Waiting")
        self.assertEqual(self.visible_rows(win), ["Alien 0", "Alien 1"])

    def test_rows_not_rewritten_when_nothing_changed(self):
        win = self.open()
        self.add_jobs(win)
        item = win.queue_table.item(0, 1)
        with mock.patch.object(item, "setText") as set_text:
            win.refresh_queue()
            set_text.assert_not_called()

    def test_narrow_window(self):
        win = self.open()
        win.resize(1440, 900)
        self.app.processEvents()
        self.assertTrue(win._studio_panes[0].isVisibleTo(win))
        win.resize(960, 600)
        self.app.processEvents()
        self.assertFalse(win._studio_panes[0].isVisibleTo(win))       # the left pane gives its room
        self.assertFalse(win.rip_later_btn.isVisibleTo(win))           # in the Disc menu
        center = win._studio_panes[1]
        from PySide6.QtGui import QFontMetrics
        if QFontMetrics(win.font()).averageCharWidth() > 8:     # a stand-in font twice as wide as a real one
            return                                              # (offscreen Windows): widths say nothing
        self.assertLessEqual(center.widget().minimumSizeHint().width(), center.viewport().width() + 2)

    def test_missing_shown_at_the_last_disc_only_when_missing(self):
        from discrip import series
        win = self.open()
        s = series.Session(show="Matador", season=1)
        shown = []
        with mock.patch.object(series, "season_length", return_value=4), \
                mock.patch.object(win, "_missing", return_value=[3]), \
                mock.patch.object(win, "_missing_text", return_value="E03 is missing"), \
                mock.patch.object(QMessageBox, "show", lambda box: shown.append(box.text())):
            self.assertTrue(win._show_missing(s, "That was the last disc."))
        self.assertIn("E03 is missing", shown[0])
        with mock.patch.object(series, "season_length", return_value=4), \
                mock.patch.object(win, "_missing", return_value=[]), \
                mock.patch.object(QMessageBox, "show", lambda box: shown.append(box.text())):
            self.assertFalse(win._show_missing(s))
        self.assertEqual(len(shown), 1)


if __name__ == "__main__":
    unittest.main()
